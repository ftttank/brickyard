"""R14211 (R14137-1): the open pages learn of a change from the console instead of asking on a timer.

GET /api/events (?family=, a member's token like /api/state) is one long chunked text/event-stream reply. It starts
with `data: {"hello": <console boot>}`, then carries `data: {"changed": true}` when what that page shows may have
changed, `{"runner": true}` when this machine's member runner wrote a different status, and `{"restart": true}`
just before the console stops to restart on new code. R14225 (R14170): right after `hello`, and after a change
only when it moved, `{"summary": {"needs_you": n, "power": state}}` for this reader (what the VS Code extension's
badge and status bar show; it replaced GET /api/summary and the extension's 5-minute timer). On each line the page reads /api/state (conditional: a 304
when nothing moved) and what it has open (the card, the attach log, the runner card).

How the console learns of a change without looking on a timer: it listens on a local UDP socket
(wakeup.Listener under wakeup.CONSOLE_PORT_FILE) whose port it writes into every family's board root and runtime
dir and into the member runner's home. Whoever writes there rings it (wakeup.ring): a board write (board.py), a
turn end (resident.py), a console action (server.py), the daemon going idle after a tick (daemon/cli.py), the
runner rewriting status.json, the picker's background count finishing (Families.on_counted). On a ring it runs
the hooks (a restart request, the module list in console.json) and compares, for each family a page has open, the
cheap file signature (App.state_sig + Families.picker_sig) with the one it last told; only pages whose family
changed get a line. Nothing here runs between rings.

A shared board (?family=shared:<local family>, R10564-2) is the host's: the first page that opens its stream starts a
relay that holds the host's /api/events open with the member token (sharedproxy.open_stream) and passes each
change on; when that stream ends, the pages' streams end too and they connect again.
"""
import json
import os
import sys
import threading
import time

from .. import members, runner, wakeup
from ..control.common import paths
from ..daemon.registry import runtime_dir
from . import sharedproxy

SETTLE_S = 0.1    # a burst of rings (a post writes the board, its poke, the action's own ring) is looked at once
CLOSE_WAIT_S = 1.0   # close(): how long the open streams get to write their `restart` line


class Push:
    def __init__(self, fams, runner_home=None):
        self.fams = fams
        self.cond = threading.Condition()
        self.subs = {}          # family key -> open streams
        self.seen = {}          # family key -> the signature last told
        self.ver = {}           # family key -> changes told so far
        self.ended = {}         # shared key -> relay streams that ended (the pages' streams end with them)
        self.relays = set()     # shared keys with a relay running
        self.sums = {}          # shared key -> the {needs_you, power} the host's stream last carried (R14225)
        self.runner_ver = 0
        self.runner_sig = None
        self.closed = False
        self.listener = None
        self.hooks = []         # called on every ring before looking (restart request, module list)
        self.runner_home = runner_home
        fams.on_counted = self.ring

    # ------------------------------------------------------------ listening
    def dirs(self):
        out = []
        for _, d in self.fams.listing():
            out += [paths(d)['board'], runtime_dir(d)]
        if self.runner_home and os.path.isdir(self.runner_home):
            out.append(self.runner_home)
        return out

    def start(self):
        """Open the socket and the thread that waits on it (the console's main does this; tests call look())."""
        self.listener = wakeup.Listener(self.dirs(), wakeup.CONSOLE_PORT_FILE)
        threading.Thread(target=self._loop, name='console-push', daemon=True).start()
        return self.listener.port

    def ring(self):
        """Wake this console's own loop (a change this process made outside a request, e.g. a count finished)."""
        if self.listener is not None:
            wakeup._send(self.listener.port)

    def _loop(self):
        while not self.closed:
            if not self.listener.wait(None):
                if not self.closed and self.listener.sock.fileno() != -1:   # not closed on purpose
                    print('ui: the wake socket failed; open pages update after their own actions only',
                          file=sys.stderr, flush=True)
                return
            time.sleep(SETTLE_S)
            self.listener.drain()
            if self.closed:
                return
            for h in list(self.hooks):
                try:
                    h()
                except Exception as e:
                    print(f'ui: wake hook {h!r}: {e!r}', file=sys.stderr, flush=True)
            try:
                self.look()
            except Exception as e:   # one bad look must not end the listening
                print(f'ui: push look: {e!r}', file=sys.stderr, flush=True)

    # ------------------------------------------------------------ what changed
    def sig(self, key):
        """What a page of family `key` shows depends on: its family's files (not a shared board's: the host
        tells), the picker (every family's count and power) and the page files (R1816: a new version reloads it)."""
        from .server import ui_version
        own = None
        if not sharedproxy.local_of(key):
            own = self.fams.get(key).state_sig()
        return own, self.fams.picker_sig(), ui_version()

    def runner_status(self):
        """This machine's member runner status without its clock fields (rewritten at every runner call)."""
        if not self.runner_home:
            return None
        r = runner.console_status()
        st = dict(r.get('status') or {})
        st.pop('t', None)
        if isinstance(st.get('contact'), dict):
            st['contact'] = {k: v for k, v in st['contact'].items() if k != 't'}
        return json.dumps([r.get('running'), st], sort_keys=True, default=str)

    def look(self):
        """Compare each open family's signature with the last one told; wake the streams of those that moved."""
        if self.listener is not None:
            try:
                self.listener.add(self.dirs())   # a family added since (the picker's New)
            except OSError:
                pass
        with self.cond:
            keys = [k for k, n in self.subs.items() if n > 0]
        moved = False
        for key in keys:
            try:
                sig = self.sig(key)
            except Exception:
                continue
            with self.cond:
                if sig != self.seen.get(key):
                    self.seen[key] = sig
                    self.ver[key] = self.ver.get(key, 0) + 1
                    moved = True
        try:
            rs = self.runner_status()
        except Exception:
            rs = self.runner_sig
        with self.cond:
            if rs != self.runner_sig:
                self.runner_sig = rs
                self.runner_ver += 1
                moved = True
            if moved:
                self.cond.notify_all()
        return moved

    def bump(self, key):
        with self.cond:
            self.ver[key] = self.ver.get(key, 0) + 1
            self.cond.notify_all()

    # ------------------------------------------------------------ one page's stream
    def stream(self, key, write, family_dir=None, query='', summary=None):
        """Serve one page's stream until the page goes, the console closes or (shared) the relay ends. `write`
        (dict) raises OSError once the page is gone. A shared key needs `family_dir` (the local family that
        joined) and the page's query for the relay. R14225 (R14170): `summary()` -> this reader's
        {needs_you, power}; it is sent after `hello` and again only when it differs from the last one sent (a
        shared board's is the one the host's stream last carried)."""
        if summary is None and sharedproxy.local_of(key):
            summary = lambda: self.sums.get(key)   # noqa: E731
        told = [None]

        def tell_summary():
            if summary is None:
                return
            try:
                s = summary()
            except Exception as e:   # a broken count must not end the stream
                print(f'ui: summary for {key}: {e!r}', file=sys.stderr, flush=True)
                return
            if s is not None and s != told[0]:
                told[0] = s
                write({'summary': s})
        try:
            first = self.sig(key)
        except Exception:
            first = None
        with self.cond:
            self.subs[key] = self.subs.get(key, 0) + 1
            self.seen.setdefault(key, first)
            mine, rmine, emine = self.ver.get(key, 0), self.runner_ver, self.ended.get(key, 0)
            relay = sharedproxy.local_of(key) and key not in self.relays
            if relay:
                self.relays.add(key)
        if relay:
            threading.Thread(target=self._relay, args=(key, family_dir, query), name='console-relay',
                             daemon=True).start()
        from .server import BOOT
        try:
            write({'hello': BOOT})
            tell_summary()
            while True:
                with self.cond:
                    while (not self.closed and self.ver.get(key, 0) == mine and self.runner_ver == rmine
                           and self.ended.get(key, 0) == emine):
                        self.cond.wait()
                    closed, v, rv, ev = self.closed, self.ver.get(key, 0), self.runner_ver, self.ended.get(key, 0)
                if closed:
                    write({'restart': True})
                    return
                if ev != emine:
                    return            # the host's stream ended: the page connects again
                if v != mine:
                    mine = v
                    write({'changed': True})
                    tell_summary()
                if rv != rmine:
                    rmine = rv
                    write({'runner': True})
        except OSError:
            return
        finally:
            with self.cond:
                self.subs[key] = max(0, self.subs.get(key, 1) - 1)
                self.cond.notify_all()

    def _relay(self, key, family_dir, query):
        """Hold the host's /api/events open for shared board `key`; each `changed` line it sends wakes the pages."""
        try:
            for msg in sharedproxy.open_stream(family_dir, '/api/events', query):
                s = msg.get('summary')
                if isinstance(s, dict):   # R14225: the host's count for this member, kept for the picker too
                    pair = {'needs_you': s.get('needs_you'), 'power': s.get('power')}
                    with self.cond:
                        self.sums[key] = pair
                    self.fams.shared_summary(key, members.shared_board(family_dir),
                                             (pair['needs_you'], pair['power']))
                if msg.get('changed') or msg.get('hello') or isinstance(s, dict):
                    self.bump(key)
                with self.cond:
                    if self.closed or not self.subs.get(key):
                        return
        except Exception as e:
            print(f'ui: shared board stream {key}: {e!r}', file=sys.stderr, flush=True)
        finally:
            with self.cond:
                self.relays.discard(key)
                self.ended[key] = self.ended.get(key, 0) + 1
                self.cond.notify_all()

    def close(self):
        """Before a restart: every open stream writes `restart` (the page then connects again to the new console)."""
        with self.cond:
            self.closed = True
            self.cond.notify_all()
            self.cond.wait_for(lambda: not any(self.subs.values()), timeout=CLOSE_WAIT_S)
        if self.listener is not None:
            wakeup._send(self.listener.port)   # the loop's select returns and sees `closed`
