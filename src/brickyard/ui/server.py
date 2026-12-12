"""The console's HTTP server: stdlib ThreadingHTTPServer, 127.0.0.1 by default, JSON in and out.

GET  /                          the page (static/index.html, app.js, app.css)
GET  /api/state                 everything below in one reply: tasks, waiting, sessions, attach targets;
                                sends an ETag, answers If-None-Match with 304 (R1220, STATE_MAX_AGE below);
                                `console` = {boot, ui, stale}: the page's live update (R1816, BOOT below)
GET  /api/events                R14211: one long text/event-stream reply telling the page when to read
                                /api/state again (ui/push.py); members too, with their token
GET  /api/summary               just this reader's picker count and power state, on explicit request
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

R8369 (members, step 1 of R8195): a request that came through a tunnel or proxy, or from another machine
(is_remote: a proxy header, a non-loopback peer or Host) is a member's: it needs `Authorization: Bearer <token>`
of a member of the family it names (brickyard.members), and may only use MEMBER_GET / MEMBER_POST (the queue:
read cards, post, quote, answer, mark read). Settings, accounts, power, instances, rewind and family admin stay
the owner's (loopback). The page files are served to anyone (public code); what a member posts or answers
carries `member=<name>` in its trigger record.

R8635-1 (Cooperate, plan R8524; brickyard.members):
GET  /api/cooperate   owner only: {enabled, code, public_url, pending, approved, members, funnel} (no hashes/tokens)
POST /api/cooperate   {op: enable|disable|regen|approve|reject|revoke, id?, name?} owner only (remote: 403);
                      R9104-1: enable/disable only record the request (`switching`), the daemon turns it
POST /api/join/apply  {code, name, credential?}  no token: a join request to the family whose code matches
POST /api/join/claim  {credential, family?, hold_s?}  no token: how it stands; the member token once after approval;
                      R14214: with hold_s (<= 25) held while still pending, answered when the owner decides

R8635-3 (the applicant's side, members.joining_op; owner only, as every route outside MEMBER_POST):
POST /api/joining     {op: apply, code, name, url?} -> send a join request to the host (url default
                      members.PUBLIC_URL) with a credential made here; {op: check} -> ask the host, store the
                      token on approval; {op: open} -> {link} to the host's board with the token; {op: forget}
/api/state's `joining` = members.joining_status (none | pending | joined | rejected | unknown | lost; no secrets)
R10564-2 (ui/sharedproxy.py): ?family=shared:<local family> (owner only) = the board that local family joined: a
                      MEMBER_GET / MEMBER_POST route is forwarded to the host with the member token kept here and
                      its reply returned as is (502 when the host cannot be reached); any other route: 403

R9163 (R9045-1, brickyard.memberwork; member token only, every body carries `api` = memberwork.API_VERSION):
POST /api/member/version   {}                         -> {api, version} (no api check)
POST /api/member/cards     {api, hold_s?}             -> {ready, held}: the cards assigned to this member
                           (R10318: with hold_s, held until one is ready or hold_s ran out; reply echoes hold_s)
POST /api/member/claim     {api, id, instance, lease_s?} -> claim one (refused 403 while cooperate is off)
POST /api/member/heartbeat {api, instance}            -> renew that runner instance's claims; {held}
POST /api/member/release   {api, id, instance}
POST /api/member/done      {api, id, instance, conclusion, basis, result, sources?.., branch?, commit?}
                           R9045-4: or {api, id, instance, fields (a worker's fields file), branch?, commit?}
POST /api/member/show      {api, id}                  -> {id, text (`ab show`, no local paths), item} (R9045-4)
POST /api/member/post      {api, instance, kind, to, title, body, parent?, refs?, after?, options?, recommend?}
POST /api/assign           {id, member|null}          owner only: whose runner works a card (null: the daemon)

R10582 (R10564-5): GET /api/runner, owner only, no family: this machine's member runner (runner.console_status:
running?, cards in hand, the last call to the host), shown in the Sessions column beside a shared board.
"""
import hashlib
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .. import gitserve, identity, members, memberwork, runner, wakeup
from ..board import ITEM_ID_RE, Board, BoardError, reader_of, split_family_id
from ..control.common import paths
from ..daemon.registry import runtime_dir
from ..control.status import mark_keepers, retire_marks
from . import actions, famadmin, memberview, router, sharedproxy, views

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
STATIC_FILES = {'/': 'index.html', '/index.html': 'index.html', '/app.js': 'app.js', '/app.css': 'app.css',
                '/idiomorph.js': 'idiomorph.js',   # R1220: vendored DOM morph (idiomorph 0.7.4, 0BSD), no CDN
                '/help.html': 'help.html'}   # R14157: the ? help dialog's text, Chinese and English
# R1220: the page's read is conditional (If-None-Match). It may be answered from the last built state while the
# family's files are unchanged, for at most STATE_MAX_AGE (what no file shows: the process table, runtime
# telemetry, other families' counts, a flag that turns with the clock such as `late`). A request without
# If-None-Match always rebuilds. R14211: no rebuild floor for a busy board any more: the page reads only when
# told (ui/push.py) that the files changed, and a floor would hand it the state from before that change.
STATE_MAX_AGE = 5.0
LOOPBACK = ('127.0.0.1', 'localhost', '::1', '[::1]')
# R8369: a tunnel (Tailscale Funnel/serve, cloudflared) or reverse proxy adds one of these; any of them = remote
PROXY_HEADERS = ('X-Forwarded-For', 'X-Forwarded-Host', 'Forwarded', 'X-Real-IP', 'Tailscale-Funnel-Request',
                 'Tailscale-User-Login', 'CF-Connecting-IP',
                 'X-AB-Member')   # R9179: a member's runner names itself remote (it then needs its token)
MEMBER_GET = {'/api/state', '/api/summary', '/api/tasks', '/api/waiting', '/api/card', '/api/titles', '/api/route',
              '/api/workloads', '/api/events'}
MEMBER_POST = {'/api/submit', '/api/quote', '/api/answer', '/api/read'}
# R9163 (R9045-1): a member's runner works its cards here (brickyard.memberwork): member token only; the owner
# at loopback gets 403 (it has no member name). The owner assigns a card with POST /api/assign {id, member}.
MEMBER_RUNNER = set(memberwork.ROUTES) | {memberwork.VERSION_PATH}
# R8635-1: the two Cooperate calls anyone may make without a token (the join code / credential is the check),
# and the owner's Cooperate controls, refused to any remote caller (403) even with a member token
JOIN_PUBLIC = {'/api/join/apply', '/api/join/claim'}
JOIN_MAX_BODY = 4096
OWNER_ONLY = {'/api/cooperate', '/api/runner'}
MAX_BODY = 48 << 20   # headroom for base64 image attachments on /api/submit & /api/quote (R2820, R2855); plain actions are tiny
CODE_HTTP = {2: 400, 3: 409, 4: 404}
CTYPES = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'}   # not the OS registry
# R1816: /api/state's `console` = {boot, ui, stale}. boot names this console process (a new one after a restart);
# ui = content hash of the page files above, read from disk on every request: a merge into the checkout this
# console runs from changes it at once and the open page reloads itself when the user is idle (app.js
# liveState); stale = this process loaded .py files that changed since it started, so the daemon restarts it
# soon (autorestart.py) and a lost connection then reads "restarting", not "offline".
BOOT = f'{os.getpid()}-{time.time():.0f}'
_ui_lock = threading.Lock()
_ui_seen = [None, None]   # (name, mtime_ns, size) of each page file, its hash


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
        self.member_cache = {}        # R8540: member -> ((owner etag, board_sig) it was built at, member etag, member json)

    def board_sig(self):
        """R10192: (mtime, size) of board.jsonl: a member's own read changes it even when the owner's state
        stays the same (the card is on a later Done page of the owner's)."""
        try:
            st = os.stat(os.path.join(paths(self.fdir)['board'], 'board.jsonl'))
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def state_sig(self):
        """R1220: a cheap signature of the files a state is built from: name, mtime and size of what sits
        directly in the family dir, _board/, _board/alive/, _runtime/, _status/ and each _status/<workload>/.
        Unchanged = a conditional poll may get the cached state (see STATE_MAX_AGE for what it cannot see)."""
        p = paths(self.fdir)
        dirs = [self.fdir, p['board'], os.path.join(p['board'], 'alive'), os.path.join(self.fdir, '_runtime'),
                p['status']]
        try:
            dirs += sorted(e.path for e in os.scandir(p['status']) if e.is_dir() and e.name != '_old')
        except OSError:
            pass
        out = []
        for i, d in enumerate(dirs):
            try:
                ents = sorted(os.scandir(d), key=lambda e: e.name)
            except OSError:
                out.append(None)
                continue
            for e in ents:
                try:   # a fresh stat for the few top-level files (a Windows dir entry lags behind an open
                    # file); the per-instance mark dirs (hundreds of files) use the listing's own stat
                    s = os.stat(e.path) if i in (0, 1, 3) else e.stat()
                except OSError:
                    continue
                out.append((e.name, s.st_mtime_ns, s.st_size))
        return tuple(out)

    def retire_marks(self, snap):
        """R402: once a day per family (and on the first request after a console start), move the alive/ and
        _status/ marks of long-silent instances to _old/, as the daemon's tick does (R333). The console's
        home family may have no daemon running (skills-setup was switched off, so its ~2300 marks were never
        retired and the first /api/state after each of the ~15 daily console restarts took ~20 s). Runs in a
        background thread so this request is not slowed; never fails the request."""
        day = time.strftime('%Y-%m-%d', time.localtime(snap.now))
        if self.marks_day == day or (self.now is not None and not self.marks_sync):   # pinned clock = a test
            return
        self.marks_day = day
        keep = mark_keepers(snap.reg.active(), snap.items)
        fdir, now = self.fdir, snap.now

        def run():
            try:
                retire_marks(fdir, Board(paths(fdir)['board']), now, keep)
            except Exception as e:
                print(f'ui: retire marks for {fdir}: {e!r}', file=sys.stderr)
        if self.marks_sync:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def snap(self):
        return views.Snapshot(self.fdir, self.now, runtime=self.runtime,
                              proc_table=self.proc_table() if self.proc_table else None)

    def attach_status(self):
        if self.runtime is not None:
            return {'enabled': True, 'runtime': getattr(self.runtime, 'name', type(self.runtime).__name__)}
        why = self.runtime_error or ('no runtime configured: start the console with --runtime <adapter> '
                                     '(or set runtime.adapter in policy.json) to talk to instances')
        return {'enabled': False, 'reason': why}

    def workloads(self, snap):
        return {'targets': [{'name': w['name'], 'kind': w['kind'], 'executor': w['executor'], 'owns': w['owns'],
                             'notes': w['notes']} for w in router.targets(snap.spec)],
                'known': snap.known, 'spec_found': snap.spec['found']}

    def state(self):
        snap = self.snap()
        self.retire_marks(snap)
        return {'family': paths(self.fdir)['name'], 'family_dir': self.fdir, 'now': snap.now,
                'tasks': views.tasks(snap), 'waiting': views.waiting(snap),
                'sessions': views.sessions(snap, self.runtime), 'workloads': self.workloads(snap),
                'overview': views.overview(snap, self.runtime),      # R11071: the "now" block at the top
                'attach': dict(self.attach_status(), instances=views.attachable(snap, self.runtime)),
                'reflect': views.reflect(snap), 'manual': views.manual(snap), 'power': views.power_state(snap), 'gateway': views.gateway(),
                'mcp': views.mcp_servers(snap.dpol), 'cooperate': members.cooperate_brief(self.fdir)}   # R8635-2

    def reader(self, member):
        """R10192: (readers entry, joined time) of who is looking: the owner (member None) or a member."""
        return reader_of(member), (members.joined(self.fdir, member) if member else None)

    def member_own(self, member, snap=None):
        """R10192: the parts of a member's /api/state that are their own: Tasks with unread / Done by their own
        reads, and the notices to the user they have not read (memberview.state puts them in)."""
        snap = snap or self.snap()
        reader, joined = self.reader(member)
        return {'tasks': views.tasks(snap, reader=reader, joined=joined),
                'notices': views.orphan_notices(snap, reader, joined)}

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
    not families. -> [(name, abs dir)]"""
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
            if Board(paths(d)['board']).exists():
                add(d)

    scan(os.path.dirname(home.rstrip('\\/')))
    for r in registered_roots(cfg):
        if os.path.isdir(r) and Board(paths(r)['board']).exists():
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
        self.counted = 0          # R14211: background counts finished so far (in picker_sig)
        self.on_counted = None    # R14211: called when one finished (ui/push.py: the open pages read again)

    @staticmethod
    def _sig(d):
        """What a cached count/power state depends on: the board files, plus (R3277) the plan (Pause edits
        its Desired) and the _runtime shutdown marker / daemon record (Terminate / Start)."""
        from ..daemon import power, selfrestart
        p = paths(d)
        out = []
        for f in (os.path.join(p['board'], 'board.jsonl'), os.path.join(p['board'], 'snapshot.json'), p['plan'],
                  power.marker_path(d), selfrestart.record_path(d)):
            try:
                s = os.stat(f)
                out.append((s.st_mtime_ns, s.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def _count(self, d, key, sig):
        try:
            snap = views.Snapshot(d, self.home.now)
            n, al = self.picker_count(views.tasks(snap), views.waiting(snap))
            pw = views.power_state(snap)['state']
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
        return tuple(self._sig(d) for _, d in self.listing()) + (self.counted,)

    @staticmethod
    def picker_count(tasks, waiting):
        """R13527: the picker's number for a family = its Tasks' Needs you cards + its Alerts count (waiting.count:
        questions no task hosts, held actions, warn/error alerts; info is not counted). The two do not overlap
        (views_waiting lists only unhosted, routed questions). -> (sum, alerts part)."""
        ny = ((tasks or {}).get('counts') or {}).get('needs_you', 0) or 0
        al = (waiting or {}).get('count', 0) or 0
        return ny + al, al

    def summary(self, d, known=None):
        """R179/R3277: (picker count, power state, alerts part) of family `d`, each None while not counted yet.
        The count is picker_count (R13527: Needs you + Alerts). `known` = that triple the caller has just
        computed for that family (the current one's /api/state), stored without recounting. Counting is in a
        background thread (sync: in this one)."""
        key, sig = os.path.normcase(d), self._sig(d)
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

    def board_summary(self, app, member):
        """Same count as this reader's picker, without building the console state or full task cards."""
        snap = app.snap()
        reader, joined = app.reader(member)
        tasks = views.tasks(snap, reader=reader, joined=joined, counts_only=True)
        waiting = views.waiting(snap)
        if member:
            waiting = memberview.waiting(waiting)
        n, _ = self.picker_count(tasks, waiting)
        return {'needs_you': n, 'power': views.power_state(snap).get('state')}

    @staticmethod
    def shared_pair(st):
        """(needs-you count, power state) of the host's member /api/state `st`: its current family's row (the
        member's own count, R10192), else the state's own tasks counts / power."""
        f = next((f for f in st.get('families') or [] if f.get('current')), None) or {}
        ny = f.get('needs_you')
        if ny is None:
            ny = ((st.get('tasks') or {}).get('counts') or {}).get('needs_you')
        return ny, f.get('power') or (st.get('power') or {}).get('state')

    def shared_summary(self, key, board, known=None):
        """Local picker reads never contact a joined host. Only an explicit shared /state or /summary
        supplies a new pair. A different host, family or member starts with no cached result."""
        with self.lock:
            if known is not None:
                self.shared_counts[key] = (board,) + tuple(known)
            have = self.shared_counts.get(key)
            return have[1:] if have and have[0] == board else (None, None)

    def fetch_shared_summary(self, key, fdir):
        """One explicit request. An older host's 403/404 must never trigger a full /api/state request."""
        board = members.shared_board(fdir)
        status, data, tag = sharedproxy.forward(fdir, 'GET', '/api/summary', '')
        if status != 200:
            return status, data, tag
        try:
            reply = json.loads(data)
        except (ValueError, RecursionError):
            reply = None
        n = reply.get('needs_you') if isinstance(reply, dict) else None
        if type(n) is not int or n < 0:
            return sharedproxy.unsupported_summary()
        power = reply.get('power')
        if power not in ('running', 'paused', 'terminated', 'never_ticked'):
            power = None
        self.shared_summary(key, board, (n, power))
        return 200, {'needs_you': n, 'power': power}, None

    @staticmethod
    def _list_tag(fl):
        return hashlib.sha1(json.dumps(fl, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:16]

    def shared_state(self, key, fdir, query, etag=None):
        """R10564-3: GET /api/state of shared board `key`: the host's member state (forwarded with the stored
        token, sharedproxy.forward) with `families` swapped for this console's own list, the shared item current
        and its count / dot taken from this reply, so the picker shows the local families too and can go back.
        -> (status, bytes, etag). ETag = the host's + '~' + a hash of that list: a 304 only when both still hold
        (a 304 from the host while the list moved asks again without the etag)."""
        htag, ltag = etag, None
        if etag and '~' in etag:
            inner, ltag = etag.strip('"').rsplit('~', 1)
            htag = '"' + inner + '"'
        status, data, tag = sharedproxy.forward(fdir, 'GET', '/api/state', query, etag=htag)
        if status == 304:
            with self.lock:
                have = self.shared_counts.get(key)
            if (have and ltag and have[0] == members.shared_board(fdir)
                    and self._list_tag(self.info(None, shared=(key, have[1:]))) == ltag):
                return 304, b'', etag
            status, data, tag = sharedproxy.forward(fdir, 'GET', '/api/state', query)
        if status != 200:
            return status, data, tag
        try:
            st = json.loads(data)
        except ValueError:
            return status, data, tag
        fl = self.info(None, shared=(key, self.shared_pair(st)))
        st['families'] = fl
        body = json.dumps(st, ensure_ascii=False).encode('utf-8')
        return 200, body, ('"' + tag.strip('"') + '~' + self._list_tag(fl) + '"') if tag else None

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

    _LAST_USED = {}   # board.jsonl path -> ((mtime_ns, size), t), see last_used

    @staticmethod
    def real_use(ev):
        """R4942: an event that counts as using the family: anything but a notice the daemon posts by itself
        (its "auto-restarted the daemon" notice lands on every family's board after each restart)."""
        return not (ev.get('op') == 'post' and ev.get('kind') == 'notice' and ev.get('from') == 'daemon')

    @classmethod
    def last_used(cls, d):
        """R4731/R4942: when family `d` was last used = the time `t` of the newest real_use event in its
        board.jsonl, read backwards from the end and cached by (mtime, size); 0 when it has none. Not the
        file's mtime: daemon notices and compact() rewrites move that on families nobody touched."""
        f = os.path.join(paths(d)['board'], 'board.jsonl')
        try:
            stt = os.stat(f)
        except OSError:
            return 0
        sig = (stt.st_mtime_ns, stt.st_size)
        hit = cls._LAST_USED.get(f)
        if hit and hit[0] == sig:
            return hit[1]
        t = 0
        try:
            with open(f, 'rb') as fh:
                end, rest = stt.st_size, b''
                while end > 0 and not t:
                    start = max(0, end - 65536)
                    fh.seek(start)
                    buf = fh.read(end - start) + rest
                    lines = buf.split(b'\n')
                    rest = lines.pop(0) if start > 0 else b''   # maybe a partial line: finish it next chunk
                    for ln in reversed(lines):
                        try:
                            ev = json.loads(ln)
                        except ValueError:
                            continue
                        if isinstance(ev, dict) and cls.real_use(ev):
                            t = float(ev.get('t') or 0)
                            if t:
                                break
                    end = start
        except OSError:
            return 0
        cls._LAST_USED[f] = (sig, t)
        return t

    def info(self, current, current_known=None, shared=None):
        """Each family for the picker: name, dir, home, current, needs_you and (R3277) power =
        running / paused / terminated / never_ticked (views.power_state; None while not counted yet).
        `current_known` = (needs_you, power, alerts) of the current family, from its own fresh state.
        R13527: needs_you = Tasks' Needs you + Alerts count (picker_count); alerts = the Alerts part of it.
        R4731: most recently used first (last_used); ties keep the listing order (home, then by name).
        R10564-1: a family that has joined a shared board is followed by that board's item: name =
        members.shared_key(<local family>), label = '<host family> · shared', shared = {family, url, name},
        no dir; it is gone once the family leaves (members.shared_board is None).
        R10564-3: its needs_you / power = shared_summary (from the host, cached). `shared` = (key, known pair)
        when the page shows that shared board (current None then): that item is the current one."""
        out = []
        skey, sknown = shared or (None, None)
        for i, (n, d) in enumerate(self.listing()):
            cur = current is not None and os.path.normcase(d) == os.path.normcase(current.fdir)
            ny, pw, al = self.summary(d, current_known if cur else None)
            out.append({'name': n, 'dir': d, 'home': i == 0, 'current': cur, 'needs_you': ny, 'power': pw,
                        'alerts': al})
        out.sort(key=lambda f: -self.last_used(f['dir']))   # stable: ties keep the listing order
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

    def state(self, app):
        st = app.state()
        n, al = self.picker_count(st.get('tasks'), st.get('waiting'))
        known = (n, (st.get('power') or {}).get('state'), al)
        fams = self.info(app, known)
        members.watch_join(app.fdir)     # R14214: a console restarted with a join request pending listens again
        return dict(st, families=fams, joining=members.joining_status(app.fdir),   # R8635-3
                    console={'boot': BOOT, 'ui': ui_version(), 'stale': console_stale(self.home.fdir)})

    @staticmethod
    def member_view(st, member, own=None):
        """R8369: what a member may see of the owner's state `st` (without `now`): only the family the token
        is for (the current one), no local paths, and the member's own name. R8635-3: not the owner's own
        join requests to other boards. R9539: a whitelist of board fields (memberview.state): nothing read
        from or worked out of the plan folder (spec, policy, skills, _runtime). R10192: `own` = App.member_own,
        their own Tasks and notices in place of the owner's."""
        return memberview.state(st, member, own)

    def member_state_reply(self, app, member, etag=None):
        """R8540: /api/state for a member, cut from the owner's cached state (state_core: same cache, same
        rules) instead of a rebuild per poll. The cut is cached per member under the owner's ETag, so a poll on
        an unchanged board costs one signature check and is a 304 when the member's own ETag still matches.
        R10192: the member's Tasks and notices are built for them (App.member_own: read / Done are their own),
        under the owner's ETag plus board.jsonl's signature (a member's read may leave the owner's state as is)."""
        otag, ocore, now = self.state_core(app, etag)
        key = (otag, app.board_sig())
        with app.state_lock:
            hit = app.member_cache.get(member)
        if hit and hit[0] == key:
            tag, core = hit[1], hit[2]
        else:
            own = app.member_own(member)
            core = json.dumps(self.member_view(json.loads(ocore), member, own),
                              ensure_ascii=False).encode('utf-8')
            tag = '"' + hashlib.sha1(core).hexdigest() + '"'
            with app.state_lock:
                app.member_cache[member] = (key, tag, core)
        if tag == etag:
            return tag, None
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
        reply, also when the rest comes from the cache."""
        def build(sig):
            t0 = time.monotonic()
            st = self.state(app)
            now = st.pop('now')
            core = json.dumps(st, ensure_ascii=False).encode('utf-8')
            tag = '"' + hashlib.sha1(core).hexdigest() + '"'
            end = time.monotonic()
            app.state_cache = (sig, end, end - t0, tag, core, now, t0)
            return tag, core, now

        if not etag:
            return build(app.state_sig())
        with app.state_lock:
            sig, c = app.state_sig(), app.state_cache
            if c and sig == c[0] and time.monotonic() - c[1] < STATE_MAX_AGE:
                return c[3], c[4], c[5] + (time.monotonic() - c[6])
            return build(sig)


def make_handler(fams):
    if isinstance(fams, App):
        fams = Families(fams)

    class Handler(BaseHTTPRequestHandler):
        server_version = 'brickyard-ui'
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):   # quiet; errors still go to stderr below
            pass

        # ---------------------------------------------------------------- plumbing
        def _host_ok(self):
            host = (self.headers.get('Host') or '').strip().lower()
            name = host.rsplit(':', 1)[0] if not host.endswith(']') else host
            bound = self.server.server_address[0]
            return name in LOOPBACK or name == str(bound).lower()

        def _is_remote(self):
            """R8369: not the owner at this machine: a proxy/tunnel header, a peer that is not loopback, or a Host
            that is not loopback / the bound host (Tailscale Funnel connects from 127.0.0.1 with the public Host)."""
            if any(self.headers.get(h) is not None for h in PROXY_HEADERS):
                return True
            peer = str(self.client_address[0] if self.client_address else '')
            if not (peer.startswith('127.') or peer in ('::1', '::ffff:127.0.0.1')):
                return True
            return not self._host_ok()

        def _member(self, family):
            """R8369: -> (member name, None) or (None, (http code, message)) for a remote request."""
            token = members.bearer(self.headers.get('Authorization'))
            if not token:
                return None, (401, 'a remote request needs Authorization: Bearer <member token>')
            try:
                app = fams.get(family)
            except BoardError:
                return None, (401, 'not a member of that board')
            name = members.check(app.fdir, token)
            if not name:
                return None, (401, 'not a member of that board (unknown or revoked token)')
            return name, None

        def _send(self, code, body, ctype='application/json; charset=utf-8', etag=None):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            if etag:
                self.send_header('ETag', etag)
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
            except members.MemberError as e:
                self._err(e.http, str(e))
            except Exception as e:   # never kill the server over one request
                print(f'ui: {self.command} {self.path}: {e!r}', file=sys.stderr)
                self._err(500, f'{type(e).__name__}: {e}')

        # ---------------------------------------------------------------- GET
        def _git(self, u):
            """R11547-1: /git/<family>/code|knowledge, a member's git remote (brickyard.gitserve): member token only,
            outside the family lock; the transfer is a git child process streamed from this thread. A refusal is
            text/plain: git prints that body to the member as `remote: <message>`."""
            def refuse(msg, code=403):
                self.close_connection = True      # a refused body (a chunked push) is not read off
                self._send(code, (msg + '\n').encode('utf-8'), 'text/plain; charset=utf-8')
            if not self._is_remote():
                return refuse('the git service is for members: it needs a member token over the shared address')
            got = gitserve.parse(u.path)
            if not got:
                return refuse('not found', 404)
            family, which, tail = got
            member, err = self._member(family)
            if err:   # 403, not 401: a 401 makes git ask a credential helper (a login window on Windows)
                return refuse(err[1])
            try:
                app = fams.get(family)

                def items():
                    with app.lock:
                        return Board(paths(app.fdir)['board']).fold()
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
            member = None
            if self._is_remote():   # R8369
                if u.path in STATIC_FILES:
                    return self._static(STATIC_FILES[u.path])
                if u.path in OWNER_ONLY:
                    return self._err(403, 'not open to members (the board owner only)')
                member, err = self._member(q.get('family'))
                if err:
                    return self._err(*err)
                if u.path not in MEMBER_GET:
                    return self._err(403, 'not open to members (the board owner only)')
            elif not self._host_ok():
                return self._err(403, 'bad Host header')
            if u.path in STATIC_FILES:
                return self._static(STATIC_FILES[u.path])
            if u.path == '/api/events':   # R14211: before the shared forward: a shared board's stream is relayed
                return self._events(q.get('family'), u.query)
            if not member and sharedproxy.local_of(q.get('family')):   # R10564-2: the joined host's board
                return self._shared('GET', u, q.get('family'), MEMBER_GET)
            if u.path == '/api/state':   # R1220: ETag / 304, cached for conditional polls

                def state():
                    if member:
                        tag, body = fams.member_state_reply(fams.get(q.get('family')), member,
                                                            self.headers.get('If-None-Match'))
                        return self._send(304 if body is None else 200, body or b'', etag=tag)
                    tag, body = fams.state_reply(fams.get(q.get('family')), self.headers.get('If-None-Match'))
                    self._send(304 if body is None else 200, body or b'', etag=tag)
                return self._guard(state)
            if u.path == '/api/runner':   # R10582: this machine's runner, whatever family the page shows
                return self._guard(lambda: self._send(200, runner.console_status()))
            routes = {
                '/api/families': lambda app: {'families': fams.info(app)},
                '/api/summary': lambda app: fams.board_summary(app, member),
                '/api/tasks': lambda app: self._tasks(app, q, member),
                '/api/waiting': lambda app: self._waiting(app, member),
                '/api/sessions': lambda app: views.sessions(app.snap(), app.runtime),
                '/api/workloads': lambda app: app.workloads(app.snap()),
                '/api/route': lambda app: self._route_preview(app, q),
                '/api/attach': lambda app: self._attach_view(app, q),
                '/api/steps': lambda app: self._steps(app, q),
                '/api/manual': lambda app: self._manual_page(app, q),
                '/api/settings': lambda app: views.settings(app.snap()),
                '/api/memory': lambda app: self._memory(app, q),
                '/api/card': lambda app: self._card(app, q, member),
                '/api/titles': lambda app: self._titles(app, q, member),
                '/api/cooperate': lambda app: members.cooperate_status(app.fdir),   # R8635-1, owner only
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

        def _events(self, key, query):
            """R14211: GET /api/events, the page's change stream (ui/push.py), chunked until either side ends it.
            A shared key is relayed from the host (Push.stream starts the relay)."""
            push = getattr(self.server, 'push', None)
            try:
                fdir = fams.get(sharedproxy.local_of(key) or key).fdir
                if sharedproxy.local_of(key):
                    sharedproxy.target(fdir)   # 409 here when that family has not joined a board
            except (BoardError, members.MemberError, actions.ControlError) as e:
                code = e.http if isinstance(e, members.MemberError) else CODE_HTTP.get(getattr(e, 'code', 4), 404)
                return self._err(code, str(e))
            if push is None:
                return self._err(503, 'this console has no change stream')
            self.close_connection = True
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Accel-Buffering', 'no')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            if self.command == 'HEAD':
                return

            def write(msg):
                data = b'data: ' + json.dumps(msg).encode('utf-8') + b'\n\n'
                self.wfile.write(b'%x\r\n%s\r\n' % (len(data), data))
                self.wfile.flush()
            push.stream(key, write, fdir, query)
            try:
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            except OSError:
                pass

        def _shared(self, method, u, key, allowed, body=None):
            """R10564-2: the owner of this console looks at the board it joined (key = sharedproxy shared key):
            forward a member route to the host with the member token kept here (sharedproxy.forward), hand the
            reply back as it came; any other route is refused here and nothing goes out."""
            if u.path not in allowed:
                return self._err(403, 'not open on a shared board (a member may use the board routes only)')

            def go():
                fdir = fams.get(sharedproxy.local_of(key)).fdir
                if method == 'GET' and u.path == '/api/state':   # R10564-3: this console's picker list in it
                    status, data, etag = fams.shared_state(key, fdir, u.query, self.headers.get('If-None-Match'))
                elif method == 'GET' and u.path == '/api/summary':
                    status, data, etag = fams.fetch_shared_summary(key, fdir)
                else:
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
            self._send(200, data, f'{ctype}; charset=utf-8')

        def _waiting(self, app, member=None):
            """GET /api/waiting; R10192: a member's notice rows are the ones they have not read."""
            snap = app.snap()
            if not member:
                return views.waiting(snap)
            return memberview.waiting(views.waiting(snap), views.orphan_notices(snap, *app.reader(member)))

        def _tasks(self, app, q, member=None):
            """R1036: no page= -> live cards + the first page of Done; page=done (R2064: old 'cancelled' = done)
            with offset= / limit= -> one more page of that bucket (the console's 'more' button).
            R10192: a member's Done is theirs (App.reader)."""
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
            reader, joined = app.reader(member)
            return views.tasks(app.snap(), page=page, reader=reader, joined=joined, **nums)

        def _route_preview(self, app, q):
            snap = app.snap()
            return router.route(q.get('text', ''), snap.spec, snap.known, fallback=snap.family)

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
            v = views.card_view(capp.snap(), cid, *capp.reader(member))   # R13079: unread is the looker's own
            if v is None:
                raise actions.ControlError(f'no card {cid} on the {fam} board' if fam else f'no card {cid} on this board')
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
                    snap = self._card_app(app, fam, member).snap()
                except actions.ControlError:
                    continue
                got = views.card_titles(snap, [c for _, c in pairs])['titles']
                out.update({raw: got[c] for raw, c in pairs if c in got})
            return {'titles': out}

        def _steps(self, app, q):
            inst, n = q.get('instance'), q.get('n')
            if not inst or not (n or '').isdigit():
                raise actions.UsageError('instance= and n= are required')
            steps = views.turn_steps(app.snap(), inst, int(n), app.runtime)
            if steps is None:
                raise actions.ControlError(f'no step detail for {inst} turn {n} (runtime keeps none)')
            return {'instance': inst, 'n': int(n), 'steps': steps}

        # ---------------------------------------------------------------- POST
        def _refuse(self, msg, code=403):
            """403 before the body was read. Read it off first (R1755): Windows resets a connection closed with
            unread data, and the client gets WinError 10053 instead of this reply. Over MAX_BODY: not read."""
            try:
                left = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                left = 0
            while 0 < left <= MAX_BODY:
                chunk = self.rfile.read(min(left, 1 << 16))
                if not chunk:
                    break
                left -= len(chunk)
            self._err(code, msg)

        def _join(self, path, body):
            """R8635-1: apply {code, name, credential?} -> {id, family, credential?}; claim {credential, family?}
            -> {state, name?, token? (once, after approval), family, url}. The family is the one whose code
            matches (apply) or that holds the credential (claim), among the families this console serves."""
            fam_dirs = [(n, d) for n, d in fams.listing()]
            if path == '/api/join/apply':
                code, name = str(body.get('code') or ''), body.get('name')
                hit = next(((n, d) for n, d in fam_dirs if members.code_matches(d, code)), None)
                if hit is None:
                    raise members.MemberError('wrong code, or cooperate is off on that board', 403)
                app = fams.get(hit[0])
                with app.lock:
                    res = members.apply(app.fdir, code, name if isinstance(name, str) else '',
                                        body.get('credential'), app.now)
                return dict(res, family=hit[0])
            cred = body.get('credential')
            want = body.get('family')
            for n, d in fam_dirs:
                if (want and n != want) or not members.find_credential(d, cred):
                    continue
                app = fams.get(n)

                def look():
                    with app.lock:
                        return members.claim(app.fdir, cred, app.now)
                res = members.held_claim(look, members.join_hold_s(body))   # R14214: held while pending
                return dict(res, family=n, url=members.PUBLIC_URL)
            return {'state': 'unknown', 'url': members.PUBLIC_URL}

        def do_POST(self):
            remote = self._is_remote()   # R8369
            member = None
            u = urlsplit(self.path)
            if u.path.startswith(gitserve.PREFIX):
                return self._git(u)
            if u.path in JOIN_PUBLIC:   # R8635-1: no token, owner or not; small bodies only
                if not remote and not self._host_ok():
                    return self._refuse('bad Host header')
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
            if remote and u.path in OWNER_ONLY:
                return self._refuse('not open to members (the board owner only)')
            if remote:
                if not members.bearer(self.headers.get('Authorization')):
                    return self._refuse('a remote request needs Authorization: Bearer <member token>', 401)
                if u.path not in MEMBER_POST and u.path not in MEMBER_RUNNER:
                    return self._refuse('not open to members (the board owner only)')
            elif not self._host_ok():
                return self._refuse('bad Host header')
            elif u.path in MEMBER_RUNNER:
                return self._refuse('a member runner call: it needs a member token over the shared address')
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
            if remote:
                member, err = self._member(body.get('family') or
                                           {k: v[0] for k, v in parse_qs(u.query).items()}.get('family'))
                if err:
                    return self._err(*err)
                if u.path in MEMBER_RUNNER:   # R9163: under the family's lock, like every board write here
                    def runner():
                        mapp = fams.get(body.get('family') or
                                        {k: v[0] for k, v in parse_qs(u.query).items()}.get('family'))
                        if u.path == '/api/member/cards':   # R10318: may hold; takes the lock per look
                            res = memberwork.held_cards(mapp.fdir, member, body, mapp.lock, family=body.get(
                                'family') or {k: v[0] for k, v in parse_qs(u.query).items()}.get('family'))
                        else:
                            with mapp.lock:
                                res = memberwork.handle(u.path, mapp.fdir, member, body)
                        self._send(200, dict(res, ok=True))
                    return self._guard(runner)
                tr = body.get('trigger')   # R8369: who sent it, kept on the board event (actions.TRIGGER_KEYS)
                body['trigger'] = dict(tr if isinstance(tr, dict) else {}, member=member)
            else:
                if isinstance(body.get('trigger'), dict):
                    body['trigger'].pop('member', None)   # only the server names a member
                key = body.get('family') or {k: v[0] for k, v in parse_qs(u.query).items()}.get('family')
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
                    res = members.joining_op(jf.fdir, g('op', ''), g('code'), g('name'), g('url'), jf.now)
                    self._send(200, dict(res, ok=True))
                return self._guard(joining)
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
                '/api/cooperate': lambda: members.cooperate_op(f, g('op', ''), g('id'), g('name'), app.now),
                '/api/assign': lambda: memberwork.assign(f, g('id', ''), g('member'), app.now),   # R9163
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
    srv = ConsoleServer((host, port), make_handler(fams))
    srv.daemon_threads = True
    srv.git_slots = gitserve.slots()      # R13206: this server's git transfers, not the process's
    srv.app = app
    srv.families = fams
    srv.push = Push(fams, runner_home)
    srv.after_request = None              # R14211: the console's main sets daemon.console.modules_keeper here
    return srv
