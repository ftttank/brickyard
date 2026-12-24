"""The console's HTTP server: stdlib ThreadingHTTPServer, 127.0.0.1 by default, JSON in and out.

GET  /                          the page (static/index.html, app.js, app.css; every page file: STATIC_FILES, open without a token)
GET  /api/state                 everything below in one reply: tasks, waiting, sessions, attach targets;
                                sends an ETag, answers If-None-Match with 304 (R1220, STATE_MAX_AGE below);
                                `console` = {boot, ui, stale}: the page's live update (R1816, BOOT below)
GET  /api/events                R14211: one long text/event-stream reply telling the page when to read
                                /api/state again (ui/push.py), and (R14225) this reader's {needs_you, power}
                                on connect and whenever one of the two moves; members too, with their token
GET  /api/tasks | /api/waiting | /api/sessions | /api/workloads
GET  /api/route?text=…          what the router would do with this text (no write)
GET  /api/attach?instance=ID    the conversation with one daemon instance (its turn history; stopped ones too)
GET  /api/steps?instance=ID&n=N what the instance said and did during turn N (Runtime.turn_steps)
GET  /api/manual?topic=reflect  the page of one manual skill: open card, the card it posts (R4893)
GET  /api/card?id=R477          any card on this board (R4160): `task` = the card as Tasks draws it (R13079), a notice's `names`;
                                id=<family>:R477 = that family's board (R13077; reply has `family`, no own/unread actions)
GET  /api/titles?ids=R1,N2      {titles: {id: title}} of the ids that are cards of this board (<family>:R1: of that one), archived ones too:
                                the page shows a named card's title beside its id in a result (R6841)
GET  /api/settings              read-only roster of the files that govern this board, grouped, with paths (R2766);
                                `policy`: the policy panel's rows (value, default, source, applies; R1311)
POST /api/submit   {text, to?, model?, modify?}   -> board post from `user` (modify: true|false|"discuss", may it
                                                     change what the family maintains, R3556; "discuss" = Discuss
                                                     only, R7652; the same for /api/quote)
POST /api/route    {id, to}                       -> unrouted task sent to a workload
POST /api/answer   {id, text, option?, modify?}   -> question answered (claim + done); option = a picked choice;
                                                     modify = the answer box's Allow changes switch: true also
                                                     authorizes the tasks that asked (R7096 A; a pick alone does not)
POST /api/cancel   {id, reason?}                  -> one of your tasks cancelled
POST /api/read     {id}                           -> a finished task marked read (leaves Active)
POST /api/quote    {id, text, images?, model?, modify?}   -> new task to the same workload, quoting a finished one
POST /api/rewind   {id}                           -> git revert of that task's commits (merge queue), or a conflict warning
POST /api/rewind_read {id}                        -> a finished rewind's warning / result marked read
POST /api/decide   {id, decision, note?}          -> approve / reject (proposal or held daemon action)
POST /api/reconcile {}                            -> reconcile re-run, proposals recorded
POST /api/attach   {instance, text}               -> one more turn (runtime.send)
     (R2717: /api/submit, /api/quote, /api/answer and /api/attach also take `trigger`: what in the page sent it,
      actions.clean_trigger; kept on the post / done event, or as an attach_trigger line in the daemon log)
POST /api/stop     {instance}                     -> stop one daemon instance (ends as stopped, not failed)
POST /api/clear    {instance}                     -> a failed daemon instance leaves Sessions (log kept)
POST /api/manual   {topic, text?}                      -> `ab plan run <family> <topic>`: a manual skill's card (R4844)
POST /api/reflect  {}                             -> = /api/manual {topic: reflect} (R783)
POST /api/reveal   {path}                       -> open a settings file in the OS file explorer (allow-listed, R2766)
POST /api/account  {op: use|add|remove, name, token?} -> select / store / delete a worker account (R478)
POST /api/worktrees {rows: [{workload, repo, base}]} -> the family's worktree repos (global policy, R730)
POST /api/code_repos {rows: [{name, repo}]} -> the family's read-only code_repos (global policy, R1109)
POST /api/policy   {scope?: family|global, changes: {key: value | {"reset": true}}} -> policy keys of the
                                                     settings panel, validated before saving (R1311; only the
                                                     keys daemon.policy.POLICY_PANEL marks editable)
POST /api/goal     {goal}                          -> replace task_plan.md's `## Goal` body (one line) and commit,
                                                     citing a done item from the user that records it (R1891)
POST /api/userprefs {values, base}                 -> save the user's config.toml (User preferences form, R2458,
                                                     R13679): values = {language, explain_in, style} only,
                                                     other lines kept; 409 when the file changed since `base`
GET  /api/memory?kind=K&name=N  one memory entry for the Memory section's editor: {text, base, exists} (R13384);
                                no kind: {memory: every kind with its entries}
POST /api/memory   {op: save|delete, kind, name?, text?, base, reason?} -> add / edit / delete one entry of any
                                                     memory kind (ui/memory.py: the reader's check, a done item
                                                     from the user, a commit); 409 when it changed since `base`
POST /api/pause    {}                           -> family power (R2267): pause (every workload Desired=paused)
POST /api/terminate {}                            -> family power: terminate (stop the daemon, marker set)
POST /api/start    {resume?}                      -> family power: start / resume (remove marker, un-pause unless
                                                     resume is false, start)
POST /api/family   {op: add|rename|remove, name, goal?, new?} -> the picker's add / rename / delete of a
                                                     plan family (R563, ui/famadmin.py; delete = move to _trash/)

POSTs must carry the header `X-AB-UI: 1` and a JSON body (a web page on another origin cannot send
that without a CORS preflight, which this server never answers), and every request's Host must be a
loopback name or the bound host (DNS-rebinding guard).

Who may do what (R16741, R16611-14; brickyard.callers): only the request's `Authorization: Bearer <token>` says, never
where it came from. Without a token there are the page files (public code), the join calls (JOIN_PUBLIC) and the
hand-over below; everything else is 401.
- this computer's own token (_runtime/owner.token of a family served here): everything;
- another device of the owner (role `owner`): all an owner sees, and the cards and conversations (DEVICE_POST);
  every other POST, and the GETs of LOCAL_GET, are for this computer only (403). A route added later is too, until it
  is listed in DEVICE_POST. Good for every family served here, whichever one it was let into;
- a member of the family named (R8369): MEMBER_GET / MEMBER_POST (the queue: read cards, post, quote, answer, mark
  read); what they post or answer carries `member=<name>` in its trigger record;
- a member's executor (R16747): none of the console's routes; only /api/member/* and /git/ below, its own cards.
An owner's token is refused unless it came at this computer or over the tailnet (reqroute.TRUSTED).
POST /api/local_token  {} -> {token}: this computer's own token for a page opened at this computer, so the user never
                      types one (R16611-11): only as callers.may_hand_over allows. The page keeps it in memory.
A page from before this rule sends no token and knows nothing of it. While it is open across the restart onto this
code its two reads are answered so that it reloads itself with what is typed kept (_old_page).
/api/state says who it answers in the header X-AB-Me: local | owner | member.

R8635-1 (Cooperate, plan R8524; brickyard.members):
GET  /api/own_devices  owner only, R16743: the "My devices" switch, one for this machine (members.own_devices_status):
                      {enabled, pending, state: public|lan|off|other|unknown, address, missing, url, last}
POST /api/own_devices  {op: enable|disable} this computer only (LOCAL_ONLY): records the wish, a daemon turns it
GET  /api/cooperate   owner only: {enabled, code, public_url, pending, approved, owner, members, funnel} (no
                      hashes/tokens); R16742: owner.devices, R17998: members, one entry per device (a member is a
                      device)
POST /api/cooperate   {op: enable|disable|regen|approve|reject|revoke|set, id?, name?, role?, key?, value?} owner
                      at this computer only; R16744: set turns a member's switch (name, key, value);
                      R9104-1: enable/disable only record the request (`switching`), the daemon turns it;
                      R16742: approve needs role owner | member
POST /api/join/info   {} -> {via, code_needed}  no token: R16742, what the registration page must ask for
POST /api/join/apply  {code?, device, credential?, family?}  no token: a join request to the family whose code
                      matches; R16742: over the tailnet without a code, to `family` (none: this console's own);
                      `name` instead of `device`: a console from before R17998
POST /api/join/claim  {credential, family?, hold_s?, peek?}  no token: how it stands; the token once after approval;
                      R14214: with hold_s (<= 25) held while still pending, answered when the owner decides;
                      R16742: peek = say 'approved' without giving the token out

R8635-3 (the applicant's side, members.joining_op; owner only, as every route outside MEMBER_POST):
POST /api/joining     {op: apply, code, device, url?} -> send a join request to the host (url default
                      members.PUBLIC_URL) with a credential made here; {op: check} -> ask the host, store the
                      token on approval; {op: open} -> {link} to the host's board with the token; {op: forget}
/api/state's `joining` = members.joining_status (none | pending | joined | rejected | unknown | lost; no secrets)
R10564-2 (ui/sharedproxy.py): ?family=shared:<local family> (owner only) = the board that local family joined,
                      with the member token kept here: R15247: a MEMBER_GET read is the host's board service view
                      (ui/boardconn.HostConn, POST <host>/api/member/view), /api/state plus this console's
                      families and console; a MEMBER_POST write is forwarded to the host console and its reply
                      returned as is; host unreachable: 502 {error, reason}; any other route: 403

R9163 (R9045-1, brickyard.memberwork; every body carries `api` = memberwork.API_VERSION). R14782: these go to the
board service (brickyard.boardsvc) as is; the token of a member's executor, or the family's owner token at loopback
(whole board); a member's device token only for version, view, watch and machine (boardsvc.who):
POST /api/member/machine   {api, device}              -> {token, id, device}: R16747, a token of its own for an executor
                           of this member on machine `device`, given once
POST /api/member/list      {api, states?, to?}        -> {seq, items} in the caller's scope (R14782)
POST /api/member/call      {api, method, args?, kwargs?} -> {value}: owner only, one Board method of cli.py's
                           (memberwork.OWNER_CALLS)
POST /api/member/version   {}                         -> {api, version} (no api check)
POST /api/member/cards     {api, hold_s?}             -> {ready, held}: the cards assigned to this member
                           (R10318: with hold_s, held until one is ready or hold_s ran out; reply echoes hold_s)
POST /api/member/claim     {api, id, instance, lease_s?} -> claim one (refused 403 while cooperate is off)
POST /api/member/heartbeat {api, instance | instances} -> renew those instances' claims; {instances, held}
                           (R14518: `instances`, a list, renews all of an executor's instances in one call)
POST /api/member/release   {api, id, instance}
POST /api/member/done      {api, id, instance, conclusion, basis, result, sources?.., branch?, commit?}
                           R9045-4: or {api, id, instance, fields (a worker's fields file), branch?, commit?}
POST /api/member/show      {api, id}                  -> {id, text (`ab show`, no local paths), item} (R9045-4)
POST /api/member/post      {api, instance, kind, to, title, body, parent?, refs?, after?, options?, recommend?}
R14518 (api 3; instances are always the member's own m.<member>.*, cards those in memberwork.in_scope):
POST /api/member/items     {api, since?, hold_s?, code?} -> {seq, items, events}: the cards in this member's scope changed
                           after seq `since`, cut to memberwork.ITEM_KEYS (and MERGE_KEYS of `merge`, R14600), and
                           their raw events after it (EVENT_KEYS, R14595) (held like cards, waking on any board write; R18251:
                           with `code`, the host.code last heard, host: {code}, and a landed merge ends the hold)
POST /api/member/wait      {api, id | idle, instance, on, fields?, resume?, deadline_s?, commit?, count_pattern?,
                           note?, delivery?} -> `ab wait` on a card that instance holds; the host daemon settles it;
                           proc:<pid> the member's executor meets (R14595); R14600: restart: needs delivery
                           {branch, commit}, taken by the merge train as done's
POST /api/member/resolve_restart {api, id, head} -> {id, met, state, why?}: R14600, the executor runs `head`; the
                           host meets the card's restart:daemon when `head` has the commit its branch landed as
POST /api/member/hand_over {api, from_instance, to_instance, ids?} -> {moved, skipped}: claims to another instance
POST /api/member/deliver   {api, id, to, via}         -> {handed}: Board.hand_over of a user's answer in scope (R14595)
POST /api/member/resolve_proc {api, pid, note?}       -> {ids}: the member's own proc:<pid> waits met (R14595)
                           post / note / read without `instance`: the member's executor itself (m.<member>.executor)
POST /api/member/note      {api, id, instance, text}  -> `ab note` on a card in scope
POST /api/member/read      {api, id, instance}        -> `ab read` of a card in scope
POST /api/member/cause     {api, id, instance, cause} -> `ab cause` on a card that instance holds (R14520)
POST /api/member/guard     {api, instance}            -> {unauthorized, held}: what the instance's modify guard and
                           cause gate read of the board (R14520; the paths stay on the member's machine)
POST /api/assign           {id, member|null}          owner only: whose runner works a card (null: the daemon)

R10582 (R10564-5): GET /api/runner, owner only, no family: this machine's member runner (memberhome.console_status:
running?, cards in hand, the last call to the host), shown in the Sessions column beside a shared board.
R14736 (R14532-2): GET /api/runner/sessions | /api/runner/attach?instance= | /api/runner/steps?instance=&n=, owner
only, no family: the instances of that executor's family folder (memberhome.console_family_dir: home/<family>) as
/api/sessions, /api/attach and /api/steps show the owner's own (views.sessions / attach_view / turn_steps), read
only. Answered by this machine's console from this machine's files; nothing goes to the host, and the host's console
refuses a member these routes, as /api/runner.
"""
import hashlib
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .. import (boardclient, boardsvc, boardview, callers, gitserve, identity, members, memberhome, memberwork,
                reqroute, wakeup)
from ..board import ITEM_ID_RE, BoardError, reader_of, split_family_id
from ..board_base import Worker
from ..control.common import is_family, paths
from ..daemon.registry import runtime_dir
from ..control.status import mark_keepers, retire_marks
from . import actions, famadmin, memberview, router, sharedproxy, views
from .boardconn import ConnError

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
STATIC_FILES = {'/': 'index.html', '/index.html': 'index.html', '/app.js': 'app.js', '/app.css': 'app.css',
                '/idiomorph.js': 'idiomorph.js',   # R1220: vendored DOM morph (idiomorph 0.7.4, 0BSD), no CDN
                '/help.html': 'help.html',   # R14157: the ? help dialog's text, Chinese and English
                # R16735: the shell Android and iOS share (shell.js): added to the home screen, opened full screen
                '/shell.js': 'shell.js', '/sw.js': 'sw.js', '/app.webmanifest': 'app.webmanifest',
                '/icon.svg': 'icon.svg', **{f'/icon-{n}.png': f'icon-{n}.png' for n in (180, 192, 512)}}
# R1220: the page's read is conditional (If-None-Match). It may be answered from the last built state while the
# family's files are unchanged, for at most STATE_MAX_AGE (what no file shows: the process table, runtime
# telemetry, other families' counts, a flag that turns with the clock such as `late`). A request without
# If-None-Match always rebuilds. R14211: no rebuild floor for a busy board any more: the page reads only when
# told (ui/push.py) that the files changed, and a floor would hand it the state from before that change.
STATE_MAX_AGE = 5.0
PEEK_WORKERS = 3   # R15248: Families.peeks' calls to the board service side by side (its listen queue holds 5)
MEMBER_GET = {'/api/state', '/api/tasks', '/api/waiting', '/api/card', '/api/titles', '/api/route',
              '/api/workloads', '/api/events'}
MEMBER_POST = {'/api/submit', '/api/quote', '/api/answer', '/api/read'}
# R16741 (R16611-10): what another device of the owner may do: work on cards, talk to the instances. Every other POST
# (credentials, sharing, settings, approvals, families, power, files of this computer) is for this computer only.
DEVICE_POST = MEMBER_POST | {'/api/route', '/api/cancel', '/api/rewind', '/api/rewind_read', '/api/attach',
                             '/api/stop', '/api/clear', '/api/manual', '/api/reflect'}
LOCAL_GET = {'/api/cooperate', '/api/own_devices'}
LOCAL_ONLY = 'only at the computer this console runs on (not from another device)'
HAND_OVER = '/api/local_token'
PAGE_MARK = 'X-AB-Page'      # sent by a page that knows tokens: never taken for an old page (_old_page)
OLD_PAGE_EVERY_S = 3.0
NEED_TOKEN = 'this console needs a token: reload the page (F5); in VS Code update the Brickyard extension'
# R9163 (R9045-1): a member's runner works its cards here (brickyard.memberwork). R14782: forwarded to the board
# service (brickyard.boardsvc, answered here while it is down); a member token, or an owner's (reqroute.TRUSTED).
# The owner assigns a card with POST /api/assign {id, member}.
MEMBER_RUNNER = set(boardsvc.ROUTES)     # R14993: with /api/member/view (boardview), the service's alone
# R8635-1: the Cooperate calls anyone may make without a token (the join code / credential / approval is the check)
JOIN_PUBLIC = {'/api/join/info', '/api/join/apply', '/api/join/claim'}
JOIN_MAX_BODY = 4096
RUNNER_VIEWS = {'/api/runner/sessions', '/api/runner/attach', '/api/runner/steps'}   # R14736
MAX_BODY = 48 << 20   # headroom for base64 image attachments on /api/submit & /api/quote (R2820, R2855); plain actions are tiny
CODE_HTTP = {2: 400, 3: 409, 4: 404}
CTYPES = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml',
          '.webmanifest': 'application/manifest+json', '.png': 'image/png'}   # not the OS registry
# R1816: /api/state's `console` = {boot, ui, stale}. boot names this console process (a new one after a restart);
# ui = content hash of the page files above, read from disk on every request: a merge into the checkout this
# console runs from changes it at once and the open page reloads itself when the user is idle (app.js
# liveState), but not told while this process is stale (console_info, R19369); stale = this process loaded .py
# files that changed since it started, so the daemon restarts it soon (autorestart.py) and a lost connection then
# reads "restarting", not "offline".
BOOT = f'{os.getpid()}-{time.time():.0f}'
_ui_lock = threading.Lock()
_ui_seen = [None, None]   # (name, mtime_ns, size) of each page file, its hash
_ui_told = [None]         # the page version last told while this process was not stale (console_info)


def ui_version():
    """R1816: -> a short hash of the page files' contents (re-hashed only when a file's mtime or size moved, so a
    checkout that only touches them does not reload open pages)."""
    stat = []
    for name in sorted(set(STATIC_FILES.values())):
        try:
            s = os.stat(os.path.join(STATIC, name))
            stat.append((name, s.st_mtime_ns, s.st_size))
        except OSError:
            stat.append((name, None, None))
    stat = tuple(stat)
    with _ui_lock:
        if _ui_seen[0] != stat:
            h = hashlib.sha1()
            for name, _, _ in stat:
                try:
                    with open(os.path.join(STATIC, name), 'rb') as fh:
                        h.update(name.encode() + b'\0' + fh.read() + b'\0')
                except OSError:
                    h.update(name.encode() + b'\0-\0')
            _ui_seen[:] = [stat, h.hexdigest()[:12]]
        return _ui_seen[1]


def console_stale(home_dir):
    """R1816: -> True when this process is the console recorded in `home_dir` and a .py file it loaded changed
    after it started (the daemon's own test, daemon/console.changed): it is about to be restarted."""
    try:
        from ..daemon import console as _console
        rec = _console.read_record(home_dir)
        if not rec or rec.get('pid') != os.getpid():
            return False
        return bool(_console.changed(rec))
    except Exception:
        return False


def console_info(home_dir):
    """-> `console` of a state reply (R1816 above). R19369: the console alone orders its restart and the pages'
    reload. While it is stale it goes on telling the version from before, so no page reloads into the restart;
    the restarted console tells the new one."""
    ui = ui_version()   # before `stale`: a merge landing between the two is then seen as stale, not told
    stale = console_stale(home_dir)
    with _ui_lock:
        if not stale or _ui_told[0] is None:
            _ui_told[0] = ui
        return {'boot': BOOT, 'ui': _ui_told[0], 'stale': stale}


class App:
    """What the handlers need: the family dir and the runtime (or None)."""

    def __init__(self, family_dir, runtime=None, runtime_error=None, now=None):
        self.fdir = os.path.abspath(family_dir)
        self.runtime = runtime
        self.runtime_error = runtime_error
        self.now = now               # tests pin the clock; None = real time / $AB_NOW
        self.lock = threading.Lock()  # one write at a time from this console (the modules also lock files)
        self.proc_table = None        # tests: a callable -> ProcTable used instead of the OS table
        self.marks_day = None         # R402: day this console last retired stale marks of this family
        self.marks_sync = False       # tests: retire in the request thread
        self.state_lock = threading.Lock()   # R1220: one rebuild at a time for the conditional polls
        self.state_cache = None       # (files signature, built at (monotonic), build seconds, etag,
        #                               state json without `now`, its `now`, build start (monotonic))
        self.member_cache = {}        # R8540: member -> (service etag, member etag, member json)
        self._conn = None             # R14993: the board connection (ui/boardconn), built on first use
        self.board_state = None       # R14993: (etag, value) of the service's last state view
        self.took = {}                # R15779: seconds of each part of the last /api/state build (Server-Timing)

    def conn(self):
        """R14993: this family's board connection: every board read of this console goes through it."""
        if self._conn is None:
            from .boardconn import Conn, register
            self._conn = register(Conn(self))   # R14994: ui/actions writes and reads through it too
        return self._conn

    def state_sig(self):
        """R1220: what a state is built from, unchanged = a cached state may answer. R15248 (R14993-C): this
        machine's files (boardview.local_sig: the family dir, _runtime, _status) and, for the board, the ETag of the
        service's state view (a conditional view call: a 304 while the board is unchanged); no look at _board.
        ui/push.py takes only the local part: it hears of the board from the service's /api/member/watch."""
        return boardview.local_sig(self.fdir), self.fetch_board_state()[0]

    def retire_marks(self, snap):
        """R402: once a day per family (and on the first request after a console start), move the alive/ and
        _status/ marks of long-silent instances to _old/, as the daemon's tick does (R333). The console's
        home family may have no daemon running (skills-setup was switched off, so its ~2300 marks were never
        retired and the first /api/state after each of the ~15 daily console restarts took ~20 s). Runs in a
        background thread so this request is not slowed; never fails the request.
        R15248 (R14993-C): the alive/ half is the board service's (owner call retire_alive, the one R14985 gave the
        daemon's tick through boardport.owner_port); the _status/ half is this machine's files and stays here."""
        day = time.strftime('%Y-%m-%d', time.localtime(snap.now))
        if self.marks_day == day or (self.now is not None and not self.marks_sync):   # pinned clock = a test
            return
        self.marks_day = day
        keep = sorted(k for k in mark_keepers(snap.reg.active(), snap.items) if k)   # a list: it goes over JSON
        fdir, now, board = self.fdir, snap.now, self.conn().board()

        def run():
            try:
                retire_marks(fdir, board, now, keep)
            except Exception as e:
                print(f'ui: retire marks for {fdir}: {e!r}', file=sys.stderr)
        if self.marks_sync:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def snap(self):
        """R14993: this machine's view (Sessions, attach, steps, overview): the cards from the board service's mirror."""
        return views.Snapshot(self.fdir, self.now, runtime=self.runtime,
                              proc_table=self.proc_table() if self.proc_table else None, board=self.conn().mirror())

    def view(self, what, member=None, token=None, **args):
        """R14993: one board view of the board service (boardview): the owner's, or a member's with their `token`."""
        return self.conn().view(what, token=token if member else None, remote=bool(member), **args)[1]

    def fetch_board_state(self):
        """R14993: the service's state view (Tasks, Alerts, workloads, power), conditional on the last one.
        -> (its etag, value)."""
        have = self.board_state
        tag, value, _ = self.conn().view('state', etag=have[0] if have else None)
        if value is None and have:
            return have
        self.board_state = (tag, value)
        return tag, value

    def attach_status(self):
        if self.runtime is not None:
            return {'enabled': True, 'runtime': getattr(self.runtime, 'name', type(self.runtime).__name__)}
        why = self.runtime_error or ('no runtime configured: start the console with --runtime <adapter> '
                                     '(or set runtime.adapter in policy.json) to talk to instances')
        return {'enabled': False, 'reason': why}

    def state(self, used=None):
        """R14993: the board part (family, tasks, waiting, workloads, power) is the board service's state view,
        fetched while this console builds what only this machine knows from its mirror of the cards. R15248:
        `used` (a dict) gets 'board_tag', the ETag of the board part this state holds (state_core's cache key)."""
        box = {}
        took = {} if used is not None else None
        lap = boardview.Laps(took)

        def fetch():
            try:
                tag, box['board'] = lap('board', self.fetch_board_state)
                if used is not None:
                    used['board_tag'] = tag
            except Exception as e:
                box['error'] = e
        th = threading.Thread(target=fetch, daemon=True)
        th.start()
        try:
            snap = lap('snap', self.snap)
            lap('retire', self.retire_marks, snap)
            local = {'family_dir': self.fdir, 'now': snap.now,
                     'sessions': lap('sessions', views.sessions, snap, self.runtime),
                     'overview': lap('overview', views.overview, snap, self.runtime),   # R11071: the "now" block
                     'attach': dict(self.attach_status(),
                                    instances=lap('attach', views.attachable, snap, self.runtime)),
                     'reflect': lap('reflect', views.reflect, snap), 'manual': lap('manual', views.manual, snap),
                     'gateway': lap('gateway', views.gateway), 'mcp': lap('mcp', views.mcp_servers, snap.dpol),
                     'cooperate': lap('cooperate', members.cooperate_brief, self.fdir)}   # R8635-2
        finally:
            th.join()
        if 'error' in box:
            raise box['error']
        if used is not None:   # R15779: the parts (the service's own parts as svc-*), for Server-Timing
            took.update(('svc-' + k, v) for k, v in (self.conn().took or {}).items())
            used['took'] = took
        return dict(box['board'], **local)

    def reader(self, member):
        """R10192: (readers entry, joined time) of who is looking: the owner (member None) or a member."""
        return reader_of(member), (members.joined(self.fdir, member) if member else None)

    def cache_reply(self, inst, n, text):
        try:
            actions.save_reply(self.fdir, inst, n, text)
        except OSError:
            pass


def registered_roots(cfg=None):
    """R2584: family roots the user registered in config.toml, so the console can switch to
    families outside its own .planning folder. Config: a top-level `family_roots = [...]`
    (also accepted under a `[console]` table). Each entry is either a family dir (has a board)
    or a parent dir whose child families are scanned. -> [abs path, ...]"""
    if cfg is None:
        try:
            cfg = identity.load_config()
        except Exception:
            cfg = {}
    roots = cfg.get('family_roots') or (cfg.get('console') or {}).get('family_roots') or []
    if isinstance(roots, str):
        roots = [roots]
    return [os.path.abspath(os.path.expanduser(str(r))) for r in roots if str(r).strip()]


def board_families(home, cfg=None):
    """R1537/R2584: the home family first, then its board-carrying siblings (same .planning
    folder), then every family reachable from a root registered in config.toml (a registered
    path that is itself a family is added directly; otherwise its children are scanned). The
    rest are deduped by path and name and sorted by name. `<family>--<workload>` plan dirs are
    not families. A family is control.common.is_family (R15248: one stat, no Board; the board service's
    family_dir answers from this listing too). -> [(name, abs dir)]"""
    home = os.path.abspath(home)
    homename = paths(home)['name']
    seen = {os.path.normcase(home)}
    names_seen = {homename}
    rest = []

    def add(d):
        d = os.path.abspath(d)
        key = os.path.normcase(d)
        name = paths(d)['name']
        if key in seen or name in names_seen:
            return
        seen.add(key)
        names_seen.add(name)
        rest.append((name, d))

    def scan(parent):
        try:
            names = sorted(os.listdir(parent))
        except OSError:
            return
        for n in names:
            d = os.path.join(parent, n)
            if '--' in n or not os.path.isdir(d):
                continue
            if is_family(d):
                add(d)

    scan(os.path.dirname(home.rstrip('\\/')))
    for r in registered_roots(cfg):
        if os.path.isdir(r) and is_family(r):
            add(r)
        else:
            scan(r)
    rest.sort(key=lambda t: t[0])
    return [(homename, home)] + rest


class Families:
    """The console's home family plus its board-carrying siblings (R1537) and any families registered
    in config.toml `family_roots` (R2584). Requests pick one with `?family=<name>`; no name = home.
    Another family's App is built on first use by `factory(dir)` (the real console loads that family's
    own runtime from the policy file's families.<name>, wherever the family lives on disk)."""

    def __init__(self, home_app, factory=None):
        self.home = home_app
        self.factory = factory or (lambda d: App(d, None, 'attach is only wired for the family this '
                                                 'console was started for', home_app.now))
        self.apps = {os.path.normcase(home_app.fdir): home_app}
        self.lock = threading.Lock()
        # R179: each family's "needs you" count for the picker. Counting a big board takes ~1-2 s
        # (console-family-switch-latency), so it runs in a background thread and is cached per family
        # until its board files change; a poll returns the last known count (None before the first one).
        self.counts = {}        # normcase(dir) -> (board files signature, count or None)
        self.counting = set()
        self.sync = False       # tests: count in the request thread
        self.shared_counts = {}   # shared key -> (public join metadata, last known count, power)
        self.shared_views = {}    # R15247: shared key -> (public join metadata, host's ETag, host's state view)
        self.counted = 0          # R14211: background counts finished so far (in picker_sig)
        self.on_counted = None    # R14211: called when one finished (ui/push.py: the open pages read again)

    def peek(self, d):
        """R15248 (R14993-C): family `d`'s board as the service last saw it, {stamp, last_used} (boardconn.Conn.peek,
        the unheld /api/member/watch); {} when its service does not answer (the picker then shows what it had)."""
        try:
            return self.app_of(d).conn().peek() or {}
        except Exception:
            return {}

    def peeks(self, dirs):
        """Families.peek of each of `dirs` at once (one loopback call each, run side by side: one after another
        they cost the picker several ms each). At most PEEK_WORKERS at a time: the service's listen queue is
        socketserver's default 5, and a connect it drops is retried by Windows only after about half a second."""
        dirs = list(dirs)
        if len(dirs) < 2:
            return {d: self.peek(d) for d in dirs}
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(PEEK_WORKERS, len(dirs)), thread_name_prefix='console-peek') as ex:
            return dict(zip(dirs, ex.map(self.peek, dirs)))

    def _sig(self, d, peek=None):
        """What a cached count/power state depends on: the board (R15248: the service's change stamp, `peek` or
        asked now), plus (R3277) the plan (Pause edits its Desired) and the _runtime shutdown marker / daemon record
        (Terminate / Start)."""
        from ..daemon import power, selfrestart
        out = [(self.peek(d) if peek is None else peek).get('stamp')]
        for f in (paths(d)['plan'], power.marker_path(d), selfrestart.record_path(d)):
            try:
                s = os.stat(f)
                out.append((s.st_mtime_ns, s.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def _count(self, d, key, sig):
        try:   # R14993: the board service's summary view of that family
            got = self.app_of(d).view('summary')
            n, al, pw = got.get('needs_you'), got.get('alerts'), got.get('power')
        except Exception as e:   # a broken sibling must not break the console
            print(f'ui: needs-you count for {d}: {e!r}', file=sys.stderr)
            n = pw = al = None
        with self.lock:
            self.counts[key] = (sig, n, pw, al)
            self.counting.discard(key)
            self.counted += 1
        if self.on_counted and not self.sync:
            self.on_counted()

    def picker_sig(self):
        """R14211: what the picker shows of every family may have changed: each one's _sig and the counts done."""
        dirs = [d for _, d in self.listing()]
        pk = self.peeks(dirs)
        return tuple(self._sig(d, pk[d]) for d in dirs) + (self.counted,)

    @staticmethod
    def picker_count(tasks, waiting):
        """R13527: the picker's number for a family = its Tasks' Needs you cards + its Alerts count (waiting.count:
        questions no task hosts, held actions, warn/error alerts; info is not counted). The two do not overlap
        (views_waiting lists only unhosted, routed questions). -> (sum, alerts part)."""
        ny = ((tasks or {}).get('counts') or {}).get('needs_you', 0) or 0
        al = (waiting or {}).get('count', 0) or 0
        return ny + al, al

    def summary(self, d, known=None, peek=None):
        """R179/R3277: (picker count, power state, alerts part) of family `d`, each None while not counted yet.
        The count is picker_count (R13527: Needs you + Alerts). `known` = that triple the caller has just
        computed for that family (the current one's /api/state), stored without recounting. Counting is in a
        background thread (sync: in this one). `peek`: the family's Families.peek, when the caller has it."""
        key, sig = os.path.normcase(d), self._sig(d, peek)
        with self.lock:
            if known is not None:
                self.counts[key] = (sig,) + tuple(known)
                return tuple(known)
            have = self.counts.get(key)
            if have and have[0] == sig:
                return have[1:]
            start = key not in self.counting
            if start:
                self.counting.add(key)
        if start:
            if self.sync:
                self._count(d, key, sig)
                return self.counts[key][1:]
            threading.Thread(target=self._count, args=(d, key, sig), daemon=True).start()
        return have[1:] if have else (None, None, None)

    def board_summary(self, app, member, token=None):
        """R14225: what /api/events pushes as `summary`: this reader's picker count and the power state, without
        building the console state or full task cards. R14993: the board service's summary view."""
        got = app.view('summary', member, token)
        return {'needs_you': got.get('needs_you'), 'power': got.get('power')}

    def app_of(self, d):
        """The App of family dir `d` (the home one, or a sibling's built once by `factory`)."""
        key = os.path.normcase(os.path.abspath(d))
        with self.lock:
            if key not in self.apps:
                a = self.factory(d)
                a.proc_table = self.home.proc_table
                self.apps[key] = a
            return self.apps[key]

    def shared_summary(self, key, board, known=None):
        """Local picker reads never contact a joined host. A shared /state, or (R14225) the `summary` line the
        host pushes on that board's stream, supplies a new pair. A different host, family or member starts with
        no cached result."""
        with self.lock:
            if known is not None:
                self.shared_counts[key] = (board,) + tuple(known)
            have = self.shared_counts.get(key)
            return have[1:] if have and have[0] == board else (None, None)

    def shared_state(self, key, fdir, etag=None):
        """R10564-3/R15247: GET /api/state of shared board `key`: the host's board service's state view for the
        member token (boardconn.HostConn, the same view() as this console's own families; the service cuts it to
        memberview's whitelist), plus what this console adds as for its own families: `families` = this console's
        own list with the shared item current and its count / dot taken from this view (so the picker shows the
        local families too and can go back) and `console` = this console's. The host's view is kept per key and
        asked for under its ETag (a 304 from the host reuses it). -> (etag, json bytes or None when `etag` still
        names the whole reply). Network trouble: boardconn.ConnError (502 + a sharedproxy.MESSAGES reason)."""
        from .boardconn import HostConn
        board = members.shared_board(fdir)
        with self.lock:
            have = self.shared_views.get(key)
        if have and have[0] != board:          # another host, family or member: start over
            have = None
        htag, st, now = HostConn(fdir).view('state', etag=have[1] if have else None)
        if st is None and have:
            st = have[2]
        else:
            with self.lock:
                self.shared_views[key] = (board, htag, st)
        n, al = self.picker_count(st.get('tasks'), st.get('waiting'))
        fl = self.info(None, shared=(key, (n, (st.get('power') or {}).get('state'))))
        st = dict(st, families=fl, console=console_info(self.home.fdir))
        core = json.dumps(st, ensure_ascii=False).encode('utf-8')
        tag = '"' + hashlib.sha1(core).hexdigest() + '"'
        if tag == etag:
            return tag, None
        if now is None:
            from ..control.common import now as real_now
            now = real_now() if self.home.now is None else self.home.now
        return tag, b'{"now": ' + json.dumps(now).encode('ascii') + b', ' + core[1:]

    # R15247: a shared board's MEMBER_GET route -> the host's board service view it reads (HostConn.view), with the
    # query arguments that view takes
    SHARED_VIEWS = {'/api/tasks': ('tasks', ('page', 'offset', 'limit')), '/api/waiting': ('waiting', ()),
                    '/api/card': ('card', ('id',)), '/api/titles': ('titles', ('ids',)),
                    '/api/route': ('route', ('text',)), '/api/workloads': ('workloads', ())}

    @classmethod
    def shared_view(cls, fdir, path, q):
        """R15247: GET `path` (not /api/state) of the board family `fdir` joined: the host's service view."""
        from .boardconn import HostConn
        what, keys = cls.SHARED_VIEWS[path]
        args = {k: q[k] for k in keys if q.get(k) not in (None, '')}
        if what == 'route':
            args.setdefault('text', '')
        return HostConn(fdir).view(what, **args)[1]

    def listing(self):
        return board_families(self.home.fdir)

    def get(self, name):
        if not name or name == paths(self.home.fdir)['name']:
            return self.home
        for n, d in self.listing():
            if n == name:
                key = os.path.normcase(d)
                with self.lock:
                    if key not in self.apps:
                        a = self.factory(d)
                        a.proc_table = self.home.proc_table
                        self.apps[key] = a
                    return self.apps[key]
        raise actions.ControlError(f'no board family {name!r} (home {self.home.fdir}, siblings, or '
                                   f'a registered family_root)')

    def runner_app(self, d):
        """R14736: the App of this machine's member executor folder `d` (None: none), built once by `factory` as a
        sibling's (its runtime from the policy, as the executor ticks with); not a family the picker lists."""
        if not d:
            return None
        key = os.path.normcase(os.path.abspath(d))
        with self.lock:
            if key not in self.apps:
                a = self.factory(d)
                a.proc_table = self.home.proc_table
                self.apps[key] = a
            return self.apps[key]

    def info(self, current, current_known=None, shared=None):
        """Each family for the picker: name, dir, home, current, needs_you and (R3277) power =
        running / paused / terminated / never_ticked (views.power_state; None while not counted yet).
        `current_known` = (needs_you, power, alerts) of the current family, from its own fresh state.
        R13527: needs_you = Tasks' Needs you + Alerts count (picker_count); alerts = the Alerts part of it.
        R4731: most recently used first (boardview.last_used, R15248: the service's, in Families.peek); ties keep
        the listing order (home, then by name).
        R10564-1: a family that has joined a shared board is followed by that board's item: name =
        members.shared_key(<local family>), label = '<host family> · shared', shared = {family, url, name},
        no dir; it is gone once the family leaves (members.shared_board is None).
        R10564-3: its needs_you / power = shared_summary (from the host, cached). `shared` = (key, known pair)
        when the page shows that shared board (current None then): that item is the current one."""
        out, used = [], {}
        skey, sknown = shared or (None, None)
        listing = self.listing()
        peeks = self.peeks(d for _, d in listing)
        for i, (n, d) in enumerate(listing):
            cur = current is not None and os.path.normcase(d) == os.path.normcase(current.fdir)
            pk = peeks[d]
            ny, pw, al = self.summary(d, current_known if cur else None, pk)
            used[d] = pk.get('last_used') or 0
            out.append({'name': n, 'dir': d, 'home': i == 0, 'current': cur, 'needs_you': ny, 'power': pw,
                        'alerts': al})
        out.sort(key=lambda f: -used[f['dir']])   # stable: ties keep the listing order
        res = []
        for f in out:
            res.append(f)
            sb = members.shared_board(f['dir'])
            if sb:
                key = members.shared_key(f['name'])
                ny, pw = self.shared_summary(key, sb, sknown if key == skey else None)
                res.append({'name': key, 'label': f"{sb['family'] or f['name']} · shared",
                            'shared': sb, 'dir': None, 'home': False, 'current': key == skey,
                            'needs_you': ny, 'power': pw})
        return res

    def state(self, app, used=None):
        st = app.state(used)
        lap = boardview.Laps((used or {}).get('took'))
        n, al = self.picker_count(st.get('tasks'), st.get('waiting'))
        known = (n, (st.get('power') or {}).get('state'), al)
        fams = lap('families', self.info, app, known)
        lap('join', members.watch_join, app.fdir)   # R14214: a console restarted with a join request pending listens again
        return dict(st, families=fams, joining=lap('join', members.joining_status, app.fdir),   # R8635-3
                    console=lap('console', console_info, self.home.fdir))

    def member_state_reply(self, app, member, etag=None, token=None):
        """R8540/R14993: /api/state for a member: the board service's state view for their token (memberview's cut,
        their own Tasks and unread notices, R10192), plus the one picker row of this family and `console`. Kept
        per member under the service's ETag: an unchanged board is a 304 from the service and from here."""
        with app.state_lock:
            hit = app.member_cache.get(member)
        stag, st, now = app.conn().view('state', etag=hit[0] if hit else None, token=token, remote=True)
        if st is None and hit:
            tag, core = hit[1], hit[2]
        else:
            ny, al = self.picker_count(st.get('tasks'), st.get('waiting'))
            row = {'name': st.get('family') or paths(app.fdir)['name'], 'dir': None, 'home': False, 'current': True,
                   'needs_you': ny, 'power': (st.get('power') or {}).get('state'), 'alerts': al}
            st = dict(st, families=[row], console=console_info(self.home.fdir))
            core = json.dumps(st, ensure_ascii=False).encode('utf-8')
            tag = '"' + hashlib.sha1(core).hexdigest() + '"'
            with app.state_lock:
                app.member_cache[member] = (stag, tag, core)
        if tag == etag:
            return tag, None
        if now is None:
            from ..control.common import now as real_now
            now = real_now() if app.now is None else app.now
        return tag, b'{"now": ' + json.dumps(now).encode('ascii') + b', ' + core[1:]

    def state_reply(self, app, etag=None):
        """/api/state for the owner: see state_core."""
        tag, core, now = self.state_core(app, etag)
        if tag == etag:
            return tag, None
        return tag, b'{"now": ' + json.dumps(now).encode('ascii') + b', ' + core[1:]

    def state_core(self, app, etag=None):
        """R1220: the owner's state as (etag, json bytes without `now`, now); the callers answer 304 when the
        caller's `etag` (its If-None-Match) still names it. The ETag is a hash of the state without `now`.
        R1236: the state holds no number that moves with the clock (only timestamps; the page counts "x ago"
        and "x left" itself), so a rebuild of an unchanged board has the same ETag and is a 304 too. Only a
        conditional request (any etag) may be served from the cache (rules at STATE_MAX_AGE); one without an
        etag (the page after the user's own action, curl, tests) always rebuilds. `now` is the time of the
        reply, also when the rest comes from the cache.
        R15248 (R14993-C): the cache key is App.state_sig's pair, this machine's files and the ETag of the board
        part the state holds; a build takes the local part before it and the board's from what it fetched (in
        parallel with the local build, as before), so a build costs no extra service call."""
        def build(lsig):
            t0 = time.monotonic()
            used = {}
            st = self.state(app, used)
            now = st.pop('now')
            t1 = time.perf_counter()
            core = json.dumps(st, ensure_ascii=False).encode('utf-8')
            tag = '"' + hashlib.sha1(core).hexdigest() + '"'
            took = used.get('took') or {}
            took['json'] = time.perf_counter() - t1
            end = time.monotonic()
            took['total'] = end - t0
            app.took = took   # R15779: the last build's parts, /api/state's Server-Timing header
            app.state_cache = ((lsig, used.get('board_tag')), end, end - t0, tag, core, now, t0)
            return tag, core, now

        if not etag:
            return build(boardview.local_sig(app.fdir))
        with app.state_lock:
            lsig, c = boardview.local_sig(app.fdir), app.state_cache
            if (c and lsig == c[0][0] and time.monotonic() - c[1] < STATE_MAX_AGE
                    and app.fetch_board_state()[0] == c[0][1]):
                return c[3], c[4], c[5] + (time.monotonic() - c[6])
            return build(lsig)


def make_handler(fams):
    if isinstance(fams, App):
        fams = Families(fams)

    class Handler(BaseHTTPRequestHandler):
        server_version = 'brickyard-ui'
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):   # quiet; errors still go to stderr below
            pass

        # ---------------------------------------------------------------- plumbing
        def _peer(self):
            return self.client_address[0] if self.client_address else ''

        def _machine_dir(self, app):
            """R16743: where a setting of the whole computer is read and set from this page: its family, or the
            console's home family when the page shows one kept elsewhere (registered_roots), whose daemon does not
            know this console."""
            home = fams.home.fdir
            beside = os.path.normcase(os.path.dirname(os.path.abspath(app.fdir))) == \
                os.path.normcase(os.path.dirname(os.path.abspath(home)))
            return app.fdir if beside else home

        def _route(self):
            """The way this request came in (reqroute.way_in): it bounds an owner's token, it gives nothing."""
            return reqroute.way_in(self.headers, self._peer())

        def _who(self, family):
            """R16741: who this request's token is, for family `family` -> members.identify's {person, device, role,
            id, local}; MemberError 401/403 (callers.identify). A member's token is looked up in that family; an
            owner's in all of them: the owner is the same person on each, and so is this computer."""
            token = self._token()
            if not token:
                raise members.MemberError(NEED_TOKEN, 401)

            def dirs():
                owner = token.startswith(members.OWNER_PREFIX)
                try:
                    yield fams.get((sharedproxy.local_of(family) if owner else None) or family).fdir
                except BoardError:        # no such family: an owner hears that from the route itself (404)
                    pass
                if owner:
                    for _, d in fams.listing():
                        yield d
            return callers.identify(dirs(), token, self._route())

        def _old_page(self, u, q):
            """R16741 (R16611-11): a page that was open before this console ran token-only code reads without a token
            for ever: its script has no hand-over. Its two reads get an answer (of nothing but this console's
            version) that makes that script reload itself when the user is idle, typed text kept (its liveState /
            maybeReload / saveDrafts): the stream says hello and then `changed` now and then; the first state read
            gives the new page version with a `families` its render() stops at before it touches the columns; the
            later ones are 304, on which it looks whether it may reload. -> True when answered.
            Only a browser's own same-origin read at this computer; a page that knows tokens sends PAGE_MARK."""
            if (u.path not in ('/api/state', '/api/events') or self._token() or self.headers.get(PAGE_MARK)
                    or self.headers.get('Sec-Fetch-Site') != 'same-origin' or self._route() != 'local'):
                return False
            if u.path == '/api/state':
                info = dict(console_info(fams.home.fdir), stale=False)
                tag = f'"reload-{info["ui"]}"'
                same = self.headers.get('If-None-Match') == tag
                body = {'family': q.get('family') or 'brickyard', 'now': time.time(), 'families': 1,
                        'console': info}
                self._send(304 if same else 200, b'' if same else body, etag=tag)
                return True
            self._stream_head()
            push = getattr(self.server, 'push', None)
            try:
                self._stream_line({'hello': BOOT})
                while not (push is not None and push.closed):
                    time.sleep(OLD_PAGE_EVERY_S)
                    self._stream_line({'changed': True})
                self._stream_line({'restart': True})
            except OSError:               # the page has reloaded
                pass
            return True

        def _hand_over(self):
            """POST /api/local_token (module doc)."""
            if not callers.may_hand_over(self.headers, self._peer()):
                return self._refuse('this computer\'s token goes only to the console\'s own page opened on it')
            self._read_off()                      # the page sends no body, another client may
            self.close_connection = True
            self._send(200, {'ok': True, 'token': members.owner_token(fams.home.fdir)})

        def _still(self, who):
            """Is the token `who` came from still usable: an open stream of a revoked device ends at its next line."""
            if who['local']:
                return True
            return any((members.identify(d, self._token()) or {}).get('id') == who['id'] for _, d in fams.listing())

        def _send(self, code, body, ctype='application/json; charset=utf-8', etag=None, headers=None):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            if etag:
                self.send_header('ETag', etag)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            if code == 304:   # R1220: no body, no Content-Type
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                return
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def _err(self, code, msg):
            self._send(code, {'error': msg})

        def _guard(self, fn):
            try:
                fn()
            except BoardError as e:
                self._err(CODE_HTTP.get(getattr(e, 'code', 4), 400), str(e))
            except ConnError as e:   # R15247: the board cannot be read: {error, reason, detail} (boardconn)
                self._send(e.http, e.reply())
            except members.MemberError as e:
                self._err(e.http, str(e))
            except Exception as e:   # never kill the server over one request
                print(f'ui: {self.command} {self.path}: {e!r}', file=sys.stderr)
                self._err(500, f'{type(e).__name__}: {e}')

        # ---------------------------------------------------------------- GET
        def _git(self, u):
            """R11547-1: /git/<family>/code|knowledge, a member's git remote (brickyard.gitserve): the token of
            their executor (R16747), or of their device (fetch: an executor that has no token of its own yet),
            outside the family lock; the transfer is a git child process streamed from this thread. A refusal is
            text/plain: git prints that body to the member as `remote: <message>`."""
            def refuse(msg, code=403):
                self.close_connection = True      # a refused body (a chunked push) is not read off
                self._send(code, (msg + '\n').encode('utf-8'), 'text/plain; charset=utf-8')
            got = gitserve.parse(u.path)
            if not got:
                return refuse('not found', 404)
            family, which, tail = got
            try:   # 403, not 401: a 401 makes git ask a credential helper (a login window on Windows)
                who = self._who(family)
            except members.MemberError as e:
                return refuse(str(e))
            if who['person'] == members.OWNER:
                return refuse('the git service is for members: it needs a member\'s token')
            member = Worker(who['person'], who['id']) if who['role'] == 'executor' else who['person']
            try:
                app = fams.get(family)

                def items():   # R15248: the cards from the board service (the connection's mirror)
                    return app.conn().mirror().load()[1]
                gitserve.serve(self, app.fdir, family, which, tail, u.query, member, items,
                               bool(members.cooperate_brief(app.fdir).get('enabled')), self.server.git_slots)
            except gitserve.GitServeError as e:
                refuse(str(e), e.http)
            except BoardError as e:
                refuse(str(e), 404)
            except Exception as e:   # never kill the server over one request
                print(f'ui: {self.command} {self.path}: {e!r}', file=sys.stderr)
                refuse(f'{type(e).__name__}: {e}', 500)

        def do_GET(self):
            u = urlsplit(self.path)
            if u.path.startswith(gitserve.PREFIX):
                return self._git(u)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path in STATIC_FILES:
                return self._static(STATIC_FILES[u.path])
            if self._old_page(u, q):
                return
            try:   # R16741: the token alone says who this is
                who = self._who(q.get('family'))
            except members.MemberError as e:
                return self._err(e.http, str(e))
            member = None
            if who['role'] != 'owner':
                if who['role'] != 'member' or u.path not in MEMBER_GET:
                    return self._err(403, 'not open to members (the board owner only)')
                member = who['person']
            elif not who['local'] and u.path in LOCAL_GET:
                return self._err(403, LOCAL_ONLY)
            me = {'X-AB-Me': 'member' if member else 'local' if who['local'] else 'owner'}
            if u.path in RUNNER_VIEWS:   # R14736: this machine's executor folder, never a family's or the host's
                return self._guard(lambda: self._send(200, self._runner_view(u.path, q)))
            if u.path == '/api/events':   # R14211: before the shared forward (R14997: push subscribes to the host)
                return self._events(q.get('family'), u.query, member, who)
            if not member and sharedproxy.local_of(q.get('family')):   # R10564-2: the joined host's board
                return self._shared('GET', u, q.get('family'), MEMBER_GET, me=me)
            if u.path == '/api/state':   # R1220: ETag / 304, cached for conditional polls

                def state():
                    if member:
                        tag, body = fams.member_state_reply(fams.get(q.get('family')), member,
                                                            self.headers.get('If-None-Match'), self._token())
                        return self._send(304 if body is None else 200, body or b'', etag=tag, headers=me)
                    app = fams.get(q.get('family'))
                    before = app.took
                    tag, body = fams.state_reply(app, self.headers.get('If-None-Match'))
                    # R15779: a state built for this request names its parts (none: answered from the cache)
                    took = app.took if app.took is not before else {'cached': 0.0}
                    self._send(304 if body is None else 200, body or b'', etag=tag,
                               headers=dict(me, **{'Server-Timing': boardview.server_timing(took)}))
                return self._guard(state)
            if u.path == '/api/runner':   # R10582: this machine's runner, whatever family the page shows
                return self._guard(lambda: self._send(200, memberhome.console_status()))
            routes = {
                '/api/families': lambda app: {'families': fams.info(app)},
                '/api/tasks': lambda app: self._tasks(app, q, member),
                '/api/waiting': lambda app: self._waiting(app, member),
                '/api/sessions': lambda app: views.sessions(app.snap(), app.runtime),
                '/api/workloads': lambda app: app.view('workloads', member, self._token()),
                '/api/route': lambda app: app.view('route', member, self._token(), text=q.get('text', '')),
                '/api/attach': lambda app: self._attach_view(app, q),
                '/api/steps': lambda app: self._steps(app, q),
                '/api/manual': lambda app: self._manual_page(app, q),
                '/api/settings': lambda app: views.settings(app.snap()),
                '/api/memory': lambda app: self._memory(app, q),
                '/api/card': lambda app: self._card(app, q, member),
                '/api/titles': lambda app: self._titles(app, q, member),
                '/api/cooperate': lambda app: members.cooperate_status(app.fdir),   # R8635-1, owner only
                '/api/own_devices': lambda app: members.own_devices_status(self._machine_dir(app)),   # R16743, owner only
            }
            fn = routes.get(u.path)
            if fn is None:
                return self._err(404, 'not found')
            if member:   # R9539: a member's reply holds board fields only
                return self._guard(lambda: self._send(200, memberview.reply(u.path, fn(fams.get(q.get('family'))))))
            self._guard(lambda: self._send(200, fn(fams.get(q.get('family')))))

        do_HEAD = do_GET

        def handle_one_request(self):
            super().handle_one_request()
            hook = getattr(self.server, 'after_request', None)   # R14211: console.json's module list (lazy imports)
            if hook:
                hook()

        def _stream_head(self):
            self.close_connection = True
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Accel-Buffering', 'no')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()

        def _stream_line(self, msg):
            data = b'data: ' + json.dumps(msg).encode('utf-8') + b'\n\n'
            self.wfile.write(b'%x\r\n%s\r\n' % (len(data), data))
            self.wfile.flush()

        def _events(self, key, query, member=None, who=None):
            """R14211: GET /api/events, the page's change stream (ui/push.py), chunked until either side ends it.
            R14997: Push.stream subscribes to the family's board service (a shared key: the host's) and writes
            `hello` only once it answered. R14225: the stream also carries this reader's {needs_you, power}
            (board_summary; a shared board's is the host's summary view)."""
            push = getattr(self.server, 'push', None)
            try:
                app = fams.get(sharedproxy.local_of(key) or key)
                fdir = app.fdir
                if sharedproxy.local_of(key):
                    sharedproxy.target(fdir)   # 409 here when that family has not joined a board
            except (BoardError, members.MemberError, actions.ControlError) as e:
                code = e.http if isinstance(e, members.MemberError) else CODE_HTTP.get(getattr(e, 'code', 4), 404)
                return self._err(code, str(e))
            if push is None:
                return self._err(503, 'this console has no change stream')
            self._stream_head()
            if self.command == 'HEAD':
                return

            def write(msg):
                if not self._still(who):   # R16741: revoked meanwhile
                    raise ConnectionError('this token no longer works')
                self._stream_line(msg)
            token = self._token()
            summary = None if sharedproxy.local_of(key) else (lambda: fams.board_summary(app, member, token))
            push.stream(key, write, fdir, query, summary)
            try:
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            except OSError:
                pass

        def _shared(self, method, u, key, allowed, body=None, me=None):
            """R10564-2: the owner of this console looks at the board it joined (key = sharedproxy shared key),
            with the member token kept here; any other route is refused here and nothing goes out.
            R15247: a read is the host's board service view through the board connection (boardconn.HostConn,
            Families.shared_state / shared_view), as for this console's own families; host unreachable = 502 +
            {error, reason} (sharedproxy.MESSAGES), never a local read. A write is still forwarded to the host
            console as it came (sharedproxy.forward)."""
            if u.path not in allowed:
                return self._err(403, 'not open on a shared board (a member may use the board routes only)')

            def go():
                fdir = fams.get(sharedproxy.local_of(key)).fdir
                if method == 'GET' and u.path == '/api/state':   # R10564-3: this console's picker list in it
                    tag, data = fams.shared_state(key, fdir, self.headers.get('If-None-Match'))
                    return self._send(304 if data is None else 200, data or b'', etag=tag, headers=me)
                if method == 'GET':
                    q = {k: v[0] for k, v in parse_qs(u.query).items()}
                    return self._send(200, fams.shared_view(fdir, u.path, q))
                status, data, etag = sharedproxy.forward(fdir, method, u.path, u.query, body,
                                                         self.headers.get('If-None-Match'))
                self._send(status, data, etag=etag)
            self._guard(go)

        def _static(self, name):
            path = os.path.join(STATIC, name)
            try:
                with open(path, 'rb') as fh:
                    data = fh.read()
            except OSError:
                return self._err(404, 'not found')
            ctype = CTYPES.get(os.path.splitext(name)[1], 'application/octet-stream')
            self._send(200, data, ctype if ctype == 'image/png' else f'{ctype}; charset=utf-8')

        def _token(self):
            return members.bearer(self.headers.get('Authorization'))

        def _waiting(self, app, member=None):
            """GET /api/waiting (the board service's view); R10192: a member's notice rows are the ones they have
            not read."""
            return app.view('waiting', member, self._token())

        def _tasks(self, app, q, member=None):
            """R1036: no page= -> live cards + the first page of Done; page=done (R2064: old 'cancelled' = done)
            with offset= / limit= -> one more page of that bucket (the console's 'more' button).
            R10192: a member's Done is theirs. R14993: the board service's view."""
            page = q.get('page') or None
            page = views.OLD_PAGES.get(page, page)
            if page is not None and page not in views.FINISHED_READ:
                raise actions.UsageError(f'page must be one of {", ".join(views.FINISHED_READ)}')
            nums = {}
            for k in ('offset', 'limit'):
                if q.get(k) is not None:
                    if not q[k].isdigit():
                        raise actions.UsageError(f'{k}= must be a whole number')
                    nums[k] = int(q[k])
            return app.view('tasks', member, self._token(), page=page, **nums)

        def _attach_view(self, app, q):
            inst = q.get('instance')
            if not inst:
                raise actions.UsageError('instance= is required')
            v = views.attach_view(app.snap(), inst, app.runtime, app.cache_reply)
            if v is None:
                raise actions.ControlError(f'no instance {inst} in the daemon registry')
            v['attach'] = app.attach_status()
            return v

        def _manual_page(self, app, q):
            topic = (q.get('topic') or '').strip()
            v = views.manual_page(app.snap(), topic) if topic else None
            if v is None:
                raise actions.ControlError(f'no manual skill `{topic}` for this plan')
            return v

        def _memory(self, app, q):
            """R13384: GET /api/memory: the Memory section's listing, or one entry's text and base."""
            from . import memory
            kind = (q.get('kind') or '').strip()
            if not kind:
                return {'memory': memory.listing(app.fdir)}
            return memory.read(app.fdir, kind, q.get('name') or '')

        def _card_app(self, app, fam, member):
            """R13077: the App a `<family>:<id>` id names (fam None or the page's own family: `app`). A member sees
            the family it was let into only."""
            if fam is None or fam == paths(app.fdir)['name']:
                return app
            if member:
                raise actions.ControlError(f'family {fam} is not open to members here')
            return fams.get(fam)

        def _card(self, app, q, member=None):
            fam, cid = split_family_id(q.get('id'))
            cid = cid.upper()
            if not ITEM_ID_RE.fullmatch(cid):
                raise actions.UsageError('id= must be a card id like R123, N45 or <family>:R123')
            capp = self._card_app(app, fam, member)
            try:   # R13079: unread is the looker's own; R14993: the board service's view
                v = capp.view('card', member, self._token(), id=cid)
            except members.MemberError as e:
                if e.http != 404:
                    raise
                raise actions.ControlError(f'no card {cid} on the {fam} board' if fam else
                                           f'no card {cid} on this board') from None
            if capp is not app:
                v['family'] = fam      # the page links the ids it names to that board
                # the drawer's Quote / Mark read / Rewind post to this page's board: none for another family's card
                if v.get('task'):
                    v['task'].update(own=False, unread=False)
            return v

        def _titles(self, app, q, member=None):
            """R13077: a `<family>:<id>` id is looked up on that family's board (an unknown family: left out)."""
            by_fam = {}
            for raw in (q.get('ids') or '').split(','):
                fam, cid = split_family_id(raw)
                cid = cid.upper()
                if ITEM_ID_RE.fullmatch(cid):
                    by_fam.setdefault(fam, []).append((f'{fam}:{cid}' if fam else cid, cid))
            out = {}
            for fam, pairs in by_fam.items():
                try:
                    capp = self._card_app(app, fam, member)
                except actions.ControlError:
                    continue
                got = capp.view('titles', member, self._token(), ids=[c for _, c in pairs])['titles']
                out.update({raw: got[c] for raw, c in pairs if c in got})
            return {'titles': out}

        def _runner_view(self, path, q):
            """R14736: GET /api/runner/* (module doc) on the App of this machine's executor folder (fams.runner_app);
            no folder yet: sessions answer {family_dir: None}, attach / steps 404."""
            app = fams.runner_app(memberhome.console_family_dir(memberhome.console_status()))
            if path == '/api/runner/sessions':
                if app is None:
                    return {'family_dir': None, 'sessions': None, 'attach': None}
                snap = app.snap()
                return {'family_dir': app.fdir, 'sessions': views.sessions(snap, app.runtime),
                        'attach': dict(app.attach_status(), instances=views.attachable(snap, app.runtime))}
            if app is None:
                raise actions.ControlError('no executor on this machine has run yet')
            if path == '/api/runner/steps':
                return self._steps(app, q)
            v = self._attach_view(app, q)
            v['can_send'] = False   # read only: the executor sends its instances' turns, not this console
            return v

        def _steps(self, app, q):
            inst, n = q.get('instance'), q.get('n')
            if not inst or not (n or '').isdigit():
                raise actions.UsageError('instance= and n= are required')
            steps = views.turn_steps(app.snap(), inst, int(n), app.runtime)
            if steps is None:
                raise actions.ControlError(f'no step detail for {inst} turn {n} (runtime keeps none)')
            return {'instance': inst, 'n': int(n), 'steps': steps}

        # ---------------------------------------------------------------- POST
        def _read_off(self):
            """Read off a body nobody needs, before the reply (R1755, R17078): Windows resets a connection closed
            before its whole body came in, and the client gets WinError 10053 instead of the reply. Over MAX_BODY:
            not read."""
            try:
                left = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                left = 0
            while 0 < left <= MAX_BODY:
                chunk = self.rfile.read(min(left, 1 << 16))
                if not chunk:
                    break
                left -= len(chunk)

        def _refuse(self, msg, code=403):
            """An error reply (403) before the body was read."""
            self._read_off()
            self._err(code, msg)

        def _join(self, path, body):
            """R8635-1: apply {code?, device, credential?, family?} -> {id, family, credential?}; claim
            {credential, family?, hold_s?, peek?} -> {state, name?, role?, token? (once, after approval), family,
            url}. The family is the one whose code matches (apply) or that holds the credential (claim), among the
            families this console serves. R16742: over the tailnet no code is needed: the family is then the one
            named, else this console's own. info {} -> {via, code_needed}: what the registration page must ask."""
            via = self._route()
            if path == '/api/join/info':
                return {'via': via, 'code_needed': members.needs_code(via)}
            fam_dirs = [(n, d) for n, d in fams.listing()]
            if path == '/api/join/apply':
                code, name, device = str(body.get('code') or '').strip(), body.get('name'), body.get('device')
                if code or members.needs_code(via):
                    hit = next((n for n, d in fam_dirs if members.code_matches(d, code)), None)
                    if hit is None:
                        raise members.MemberError('wrong code, or cooperate is off on that board', 403)
                    app = fams.get(hit)
                else:
                    app = fams.get(body.get('family') or None)
                    hit = next((n for n, d in fam_dirs if os.path.normcase(d) == os.path.normcase(app.fdir)),
                               os.path.basename(app.fdir))
                with app.lock:
                    res = members.apply(app.fdir, code, name if isinstance(name, str) else '',
                                        body.get('credential'), app.now, device if isinstance(device, str) else '',
                                        via, reqroute.tailnet_addr(self.headers) if via == 'tailnet' else None)
                return dict(res, family=hit)
            cred = body.get('credential')
            want = body.get('family')
            for n, d in fam_dirs:
                if (want and n != want) or not members.find_credential(d, cred):
                    continue
                app = fams.get(n)

                def look():
                    with app.lock:
                        return members.claim(app.fdir, cred, app.now, peek=bool(body.get('peek')), via=via)
                res = members.held_claim(look, members.join_hold_s(body))   # R14214: held while pending
                return dict(res, family=n, url=members.PUBLIC_URL)
            return {'state': 'unknown', 'url': members.PUBLIC_URL}

        def _board_call(self, u):
            """R14782: /api/member/* goes to the board service (brickyard.boardsvc, its own process) as is, with
            X-AB-Forwarded naming the way it came in; when no service is recorded or it cannot be reached: 503
            (R14994: the console neither reads nor writes the board itself; only AB_BOARD_TRANSPORT=inproc, the
            tests, answers here with the service's code, under this console's family lock). The caller needs a
            token: a member's or the family's owner token (boardsvc.who decides)."""
            token, route = self._token(), self._route()
            if not token:
                return self._refuse('a board call needs Authorization: Bearer <member or owner token>', 401)
            try:    # here too: a service not yet restarted onto this code knows only the mark 'remote'
                callers.refuse_owner_route(token, route)
            except members.MemberError as e:
                return self._refuse(str(e), e.http)
            if self.headers.get('X-AB-UI') != '1':
                return self._refuse('missing X-AB-UI header')
            n = int(self.headers.get('Content-Length') or 0)
            if n > MAX_BODY:
                return self._refuse('body too large', 413)
            raw = self.rfile.read(n) if n else b''
            got = boardsvc.forward(fams.home.fdir, u.path, u.query, self.headers, raw, route)
            if got is not None:
                return self._send(got[0], got[1])
            if u.path == boardview.VIEW_PATH and not boardclient.inproc():   # R14993: the service's alone
                return self._err(503, 'the board service of this machine is not running: the board cannot be read '
                                      'now (the daemon starts it again on its next tick)')
            if not boardclient.inproc():          # R14994: nor written here; inproc (tests) = the service's code
                return self._err(503, 'the board service of this machine is not running: the board cannot be '
                                      'written now (the daemon starts it again on its next tick)')

            def here():
                try:
                    body = json.loads(raw.decode('utf-8') or '{}')
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self._err(400, 'body must be a JSON object')
                family = body.get('family') or {k: v[0] for k, v in parse_qs(u.query).items()}.get('family')
                try:
                    app = fams.get(family)
                except BoardError:
                    raise members.MemberError('not a member of that board', 401)
                member = boardsvc.who(app.fdir, token, route, u.path, body)
                if u.path == boardview.VIEW_PATH:     # R14997: inproc (tests) only, the service's views code
                    tag, value, now = app.conn()._local_views().view(member, body)
                    if value is None:
                        return self._send(304, b'', etag=tag)
                    return self._send(200, boardsvc.jsonable({'etag': tag, 'now': now, 'value': value, 'ok': True}))
                res = boardsvc.answer(u.path, app.fdir, member, body, app.lock, family=family)
                self._send(200, dict(boardsvc.jsonable(res), ok=True))
            return self._guard(here)

        def do_POST(self):
            u = urlsplit(self.path)
            if u.path.startswith(gitserve.PREFIX):
                return self._git(u)
            if u.path in JOIN_PUBLIC:   # R8635-1: no token; small bodies only
                if self.headers.get('X-AB-UI') != '1':
                    return self._refuse('missing X-AB-UI header')
                n = int(self.headers.get('Content-Length') or 0)
                if n > JOIN_MAX_BODY:
                    return self._refuse('body too large', 413)
                try:
                    body = json.loads((self.rfile.read(n) if n else b'{}').decode('utf-8') or '{}')
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self._err(400, 'body must be a JSON object')
                return self._guard(lambda: self._send(200, dict(self._join(u.path, body), ok=True)))
            if u.path == HAND_OVER:
                return self._hand_over()
            if u.path in MEMBER_RUNNER:   # R14782: the board service's calls
                return self._board_call(u)
            token = self._token()       # R16741: what its kind already rules out is refused before the body is read
            if not token:
                return self._refuse(NEED_TOKEN, 401)
            try:
                callers.refuse_owner_route(token, self._route())
            except members.MemberError as e:
                return self._refuse(str(e), e.http)
            if not token.startswith(members.OWNER_PREFIX) and u.path not in MEMBER_POST:
                return self._refuse('not open to members (the board owner only)')
            if self.headers.get('X-AB-UI') != '1':
                return self._refuse('missing X-AB-UI header')
            n = int(self.headers.get('Content-Length') or 0)
            if n > MAX_BODY:
                return self._err(413, 'body too large')
            raw = self.rfile.read(n) if n else b'{}'
            try:
                body = json.loads(raw.decode('utf-8') or '{}')
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._err(400, 'body must be a JSON object')
            key = body.get('family') or {k: v[0] for k, v in parse_qs(u.query).items()}.get('family')
            try:
                who = self._who(key)
            except members.MemberError as e:
                return self._err(e.http, str(e))
            member = who['person'] if who['role'] == 'member' else None
            if not member and who['role'] != 'owner':
                return self._err(403, 'not open to an executor')
            if who['role'] == 'owner' and not who['local'] and u.path not in DEVICE_POST:
                return self._err(403, LOCAL_ONLY)
            if member:
                tr = body.get('trigger')   # R8369: who sent it, kept on the board event (actions.TRIGGER_KEYS)
                body['trigger'] = dict(tr if isinstance(tr, dict) else {}, member=member)
            else:
                if isinstance(body.get('trigger'), dict):
                    body['trigger'].pop('member', None)   # only the server names a member
                if sharedproxy.local_of(key):   # R10564-2: the joined host's board; the host names the member
                    return self._shared('POST', u, key, MEMBER_POST, body)
            g = body.get
            if u.path == '/api/family':   # R563: acts on the set of families, not inside one (`name` = which)
                def admin():
                    with fams.home.lock:
                        res = famadmin.run(fams, g('op', ''), g('name'), g('new'), g('goal'), fams.home.now)
                    self._send(200, dict(res, ok=True))
                return self._guard(admin)
            fam = g('family') or {k: v[0] for k, v in parse_qs(u.query).items()}.get('family')
            if u.path == '/api/joining':   # R8635-3: talks to another console: not under this family's lock
                def joining():
                    jf = fams.get(fam)
                    res = members.joining_op(jf.fdir, g('op', ''), g('code'), g('name'), g('url'), jf.now,
                                             g('device'))
                    self._send(200, dict(res, ok=True))
                return self._guard(joining)
            if u.path == '/api/own_devices':   # R16743: asks tailscale: not under this family's lock either
                def own_devices():
                    df = fams.get(fam)
                    self._send(200, dict(members.own_devices_op(self._machine_dir(df), g('op', ''), df.now), ok=True))
                return self._guard(own_devices)
            fam = g('family') or {k: v[0] for k, v in parse_qs(u.query).items()}.get('family')
            try:
                app = fams.get(fam)
            except BoardError as e:
                return self._err(CODE_HTTP.get(getattr(e, 'code', 4), 400), str(e))
            f = app.fdir
            routes = {
                '/api/submit': lambda: actions.submit(f, g('text', ''), g('to') or None, app.now, g('images') or None,
                                                      g('model') or None, g('trigger'), g('modify'),
                                                      g('effort') or None),
                '/api/route': lambda: actions.route_task(f, g('id', ''), g('to', ''), app.now),
                '/api/answer': lambda: actions.answer(f, g('id', ''), g('text', ''), app.now, g('option') or None,
                                                            g('trigger'), g('modify')),
                '/api/read': lambda: actions.mark_read(f, g('id', ''), app.now, member=member),   # R10192
                '/api/quote': lambda: actions.quote(f, g('id', ''), g('text', ''), app.now,
                                                    g('images') or None, g('model') or None, g('trigger'),
                                                    g('modify'), g('effort') or None),
                '/api/rewind': lambda: actions.rewind(f, g('id', ''), app.now),
                '/api/rewind_read': lambda: actions.rewind_read(f, g('id', '')),
                '/api/cancel': lambda: actions.cancel(f, g('id', ''), g('reason', ''), app.now),
                '/api/decide': lambda: actions.decide(f, g('id', ''), g('decision', ''), g('note')),
                '/api/reconcile': lambda: actions.reconcile(f),
                '/api/attach': lambda: actions.attach(f, app.runtime, g('instance', ''), g('text', ''), app.now,
                                                      trigger=g('trigger')),
                '/api/stop': lambda: actions.stop_instance(f, g('instance', ''), app.now),
                '/api/clear': lambda: actions.clear_instance(f, g('instance', ''), app.now),
                '/api/cleanup_worktree': lambda: actions.cleanup_worktree(f, g('instance', ''), app.now),
                '/api/manual': lambda: actions.request_manual(f, g('topic', ''), g('text', '')),
                '/api/reflect': lambda: actions.request_reflect(f),
                '/api/reveal': lambda: actions.reveal(f, g('path', ''), app.now),
                '/api/adapter': lambda: actions.set_adapter(f, g('adapter', ''), g('options'), app.now),
                '/api/worktrees': lambda: actions.set_worktrees(f, g('rows'), app.now),
                '/api/code_repos': lambda: actions.set_code_repos(f, g('rows'), app.now),
                '/api/policy': lambda: actions.set_policy(f, g('scope'), g('changes'), app.now),
                '/api/goal': lambda: actions.set_goal(f, g('goal', ''), app.now),
                '/api/userprefs': lambda: actions.set_userprefs(f, g('values'), g('base', ''), app.now),
                '/api/memory': lambda: actions.set_memory(f, g('op', ''), g('kind', ''), g('name', ''), g('text'),
                                                          g('base', ''), g('reason', ''), app.now),
                '/api/account': lambda: actions.set_account(f, g('op', ''), g('name'), g('token'), app.now),
                '/api/pause': lambda: actions.pause_family(f, app.now),
                '/api/terminate': lambda: actions.terminate_family(f, app.now),
                '/api/start': lambda: actions.start_family(f, app.now, g('resume') is not False),
                '/api/cooperate': lambda: members.cooperate_op(f, g('op', ''), g('id'), g('name'), app.now,
                                                                g('role'), g('key'), g('value')),      # R16744: op set
                '/api/assign': lambda: actions.assign(f, g('id', ''), g('member'), app.now),   # R9163
            }
            fn = routes.get(u.path)
            if fn is None:
                return self._err(404, 'not found')

            def run():
                with app.lock:
                    res = fn()
                # R14207: the daemon no longer polls the files an action writes (decisions, instances.json, the
                # policy, rewinds, cooperate): wake it to look; a board write already rang it
                wakeup.ring(runtime_dir(f))
                self._send(200, dict(res, ok=True))
            self._guard(run)

    return Handler


class ConsoleServer(ThreadingHTTPServer):
    # R7782: on Windows SO_REUSEADDR (the stdlib default here) lets a second console bind the same port and
    # answer instead of the registered one (R7775: an orphan from a restart/watchdog race served stale code for
    # hours). Without it the second bind fails, so a duplicate console exits at once. POSIX SO_REUSEADDR never
    # allows two listeners, and is needed there to rebind past TIME_WAIT, so it stays on there.
    allow_reuse_address = os.name != 'nt'


def make_server(family_dir, host='127.0.0.1', port=8765, runtime=None, runtime_error=None, now=None,
                family_factory=None, runner_home=None):
    """family_factory(dir) -> App for a sibling board family (R1537); default: no attach runtime there.
    R14211: srv.push tells open pages of changes; it listens once srv.push.start() is called (the console's main;
    runner_home = the member runner's home it also listens in)."""
    from .push import Push
    app = App(family_dir, runtime, runtime_error, now)
    fams = Families(app, family_factory)
    members.owner_token(app.fdir)         # R16741: this computer's token is there before anyone asks (the page, VS Code)
    srv = ConsoleServer((host, port), make_handler(fams))
    srv.daemon_threads = True
    srv.git_slots = gitserve.slots()      # R13206: this server's git transfers, not the process's
    srv.app = app
    srv.families = fams
    srv.push = Push(fams, runner_home)
    srv.after_request = None              # R14211: the console's main sets daemon.console.modules_keeper here
    return srv
