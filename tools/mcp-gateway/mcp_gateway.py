"""Lazy MCP gateway (R2630).

One stdio MCP server that fronts N backend MCP servers. A session talks to this
single entry point; each backend is a child process started lazily on its first
`tools/call` and reused afterwards. Pure stdlib, no third-party deps.

Framing: newline-delimited JSON-RPC 2.0 over stdio (the current MCP stdio
transport). One JSON object per line, in and out.

Design / lazy-loading tradeoff
------------------------------
`tools/list` is answered from a STATIC per-backend tool manifest kept in the
config file (``backends.<name>.tools``) WITHOUT starting any backend. Tool names
are namespaced as ``<backend>__<tool>`` so routing a later ``tools/call`` back to
the owning backend is unambiguous. The backend process is spawned only on the
first ``tools/call`` that targets it (handshake done once), then kept hot and
reused for every following call. Rationale: a session's very first act after
`initialize` is usually `tools/list`; starting every backend just to enumerate
tools would defeat laziness and pay full startup cost up front. The price is that
the manifest must be supplied in config (or harvested once and cached there); a
backend whose real tool set drifts from its manifest would mislead `tools/list`
until the manifest is refreshed. For a small, curated backend set that is the
right trade.

Meta mode (R583, the default)
-----------------------------
With ~200 backend tools, even the names alone cost context in every session.
So by default `tools/list` shows only META_TOOLS (list_backends, search_tools,
describe_tool, call_tool); a session looks a tool up and calls it through them.
The same tools stay callable (also directly by ``<backend>__<tool>``); only the
listing shrinks. ``--expose all`` / env ``MCP_GATEWAY_EXPOSE=all`` / config
``"expose": "all"`` brings the full listing back.

Run
---
    python mcp_gateway.py --config backends.json          # serve on stdio
    python mcp_gateway.py --status [--config backends.json]  # print state JSON

State interface (for the read-only UI, R2625)
---------------------------------------------
A JSON file, written atomically, default ``~/.mcp-gateway/state.json`` (override
with config ``state_file`` or env ``MCP_GATEWAY_STATE``). See README.md for the
exact schema and refresh timing.
"""
import argparse
import datetime
import difflib
import json
import os
import signal
import subprocess
import sys
import threading

SCHEMA_VERSION = 1
PROTOCOL_VERSION = "2024-11-05"
GATEWAY_NAME = "mcp-gateway"
GATEWAY_VERSION = "0.2.0"
META_TOOLS = ("list_backends", "search_tools", "describe_tool", "call_tool")
SEARCH_LIMIT = 20


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_state_file():
    """An explicitly chosen single state file (env MCP_GATEWAY_STATE), or None.
    None means the default per-gateway layout, see state_target()."""
    env = os.environ.get("MCP_GATEWAY_STATE")
    return os.path.abspath(env) if env else None


def default_state_dir():
    env = os.environ.get("MCP_GATEWAY_STATE_DIR")
    if env:
        return os.path.abspath(env)
    return os.path.join(os.path.expanduser("~"), ".mcp-gateway", "state")


def state_target(cfg):
    """-> ("file", path) when config `state_file` or env MCP_GATEWAY_STATE names
    one shared file (the old layout, kept for compatibility), else ("dir", path):
    each gateway writes <dir>/<pid>.json and removes it on exit (R3202), so
    gateways started from different configs no longer overwrite each other."""
    explicit = (cfg or {}).get("state_file") or default_state_file()
    if explicit:
        return "file", os.path.abspath(explicit)
    return "dir", os.path.abspath((cfg or {}).get("state_dir") or default_state_dir())


def _log_dir(kind, path):
    # file mode: logs/ next to the state file; dir mode: logs/ next to state/
    # (both give ~/.mcp-gateway/logs for the defaults)
    return os.path.join(os.path.dirname(path), "logs")


def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return ctypes.get_last_error() == 5   # exists, not ours to query
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return True
            return code.value == 259             # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def merged_status(state_dir):
    """--status in dir mode: the live gateways' files merged (R3202). Backends =
    union, newest gateway's manifest first; a backend is hot if any gateway has
    it hot; gateways whose backend list differs from the newest are flagged."""
    live = []
    try:
        names = sorted(os.listdir(state_dir))
    except OSError:
        names = []
    for fn in names:
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(state_dir, fn), encoding="utf-8") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        g = st.get("gateway") if isinstance(st, dict) else None
        if isinstance(g, dict) and g.get("status") == "running" and _pid_alive(g.get("pid")):
            live.append(st)
    live.sort(key=lambda s: s["gateway"].get("started_at") or "", reverse=True)
    backends, order = {}, []
    for st in live:
        for b in st.get("backends") or []:
            if not isinstance(b, dict) or not b.get("name"):
                continue
            m = backends.get(b["name"])
            if m is None:
                m = backends[b["name"]] = dict(b, call_count=0, in_newest=st is live[0])
                order.append(b["name"])
            if b.get("status") == "hot" or (b.get("status") == "error" and m["status"] == "lazy"):
                m["status"] = b["status"]
            m["call_count"] += b.get("call_count") or 0
    newest = [b.get("name") for b in (live[0].get("backends") or [])] if live else []
    gws = [{"pid": s["gateway"].get("pid"), "started_at": s["gateway"].get("started_at"),
            "config_path": s["gateway"].get("config_path"),
            "backends": [b.get("name") for b in s.get("backends") or []],
            "differs": sorted(b.get("name") for b in s.get("backends") or []) != sorted(newest)}
           for s in live]
    return {"schema_version": SCHEMA_VERSION, "state_dir": state_dir,
            "gateway": {"status": "running" if live else "stopped", "count": len(live),
                        "pids": [g["pid"] for g in gws]},
            "backends": [backends[n] for n in order], "gateways": gws}


def _atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


class Backend:
    """A single lazily-started backend MCP server."""

    def __init__(self, name, spec, log_dir):
        self.name = name
        self.command = list(spec["command"])
        self.cwd = spec.get("cwd")
        self.env = spec.get("env")
        self.tools = spec.get("tools", [])      # static manifest for tools/list
        self.description = spec.get("description")   # optional one-liner
        self.log_path = os.path.join(log_dir, "backend-%s.log" % name)
        self.proc = None
        self.status = "lazy"                     # lazy | hot | error
        self.pid = None
        self.started_at = None
        self.call_count = 0
        self.last_error = None
        self._next_id = 0
        self._lock = threading.Lock()

    # --- state snapshot -------------------------------------------------
    def snapshot(self):
        return {
            "name": self.name,
            "status": self.status,
            "pid": self.pid,
            "started_at": self.started_at,
            "tools": [t.get("name") for t in self.tools],
            "call_count": self.call_count,
            "last_error": self.last_error,
        }

    # --- lifecycle ------------------------------------------------------
    def _spawn(self):
        env = dict(os.environ)
        if self.env:
            env.update(self.env)
        logfh = open(self.log_path, "a", encoding="utf-8")
        extra = {}
        if os.name != "nt":
            extra["start_new_session"] = True    # own process group: killpg on shutdown
        self.proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=logfh,
            cwd=self.cwd,
            env=env,
            bufsize=0,
            **extra
        )
        self.pid = self.proc.pid
        self.started_at = _now()

    def _send(self, msg):
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def _read_until(self, want_id):
        """Read backend stdout lines until the response with id == want_id.
        Skips notifications and unrelated responses. Raises on EOF."""
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("backend %s closed its output (dead)" % self.name)
            line = line.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # log noise on stdout; ignore
            if isinstance(msg, dict) and msg.get("id") == want_id:
                return msg

    def _rid(self):
        self._next_id += 1
        return "gw-%s-%d" % (self.name, self._next_id)

    def _handshake(self):
        rid = self._rid()
        self._send({
            "jsonrpc": "2.0", "id": rid, "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": GATEWAY_NAME, "version": GATEWAY_VERSION},
            },
        })
        self._read_until(rid)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def ensure_hot(self):
        """Start + handshake the backend if it is not already running."""
        if self.status == "hot" and self.proc and self.proc.poll() is None:
            return
        self._spawn()
        self._handshake()
        self.status = "hot"

    def call_tool(self, tool_name, arguments):
        """Forward a tools/call to this backend. Returns the JSON-RPC result dict
        or raises on transport failure."""
        with self._lock:
            self.ensure_hot()
            rid = self._rid()
            self._send({
                "jsonrpc": "2.0", "id": rid, "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments or {}},
            })
            resp = self._read_until(rid)
            self.call_count += 1
            return resp

    def list_tools(self):
        """Ask the running backend for its full tool list (follows nextCursor)."""
        tools, cursor = [], None
        while True:
            rid = self._rid()
            msg = {"jsonrpc": "2.0", "id": rid, "method": "tools/list"}
            if cursor:
                msg["params"] = {"cursor": cursor}
            self._send(msg)
            resp = self._read_until(rid)
            if "error" in resp:
                raise RuntimeError("tools/list failed: %s" % resp["error"])
            res = resp.get("result") or {}
            tools.extend(res.get("tools") or [])
            cursor = res.get("nextCursor")
            if not cursor:
                return tools

    def shutdown(self):
        """Stop the backend and everything it started (R3182): a backend launched
        through a wrapper (`cmd /c npx ...`) has its real server as a grandchild,
        which terminate() alone would leave behind as an orphan."""
        if self.proc and self.proc.poll() is None:
            try:
                _kill_tree(self.proc)
            except Exception:
                pass
        self.status = "lazy" if self.last_error is None else "error"


def _kill_tree(proc, timeout=3):
    """Kill proc and all its descendants. Windows: taskkill /T; POSIX: the
    process group (the backend was started in its own session)."""
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15)
        except Exception:
            pass
        if proc.poll() is None:
            proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            proc.terminate()
        try:
            proc.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass


def harvest(config_path, name):
    """Start backend `name` once, fetch its real tools/list and store it as the
    static manifest (backends.<name>.tools) in the config file (R3182). Run it
    after adding a backend or bumping its pinned version."""
    with open(config_path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    spec = (cfg.get("backends") or {}).get(name)
    if spec is None:
        raise SystemExit("no backend %r in %s" % (name, config_path))
    log_dir = _log_dir(*state_target(cfg))
    os.makedirs(log_dir, exist_ok=True)
    be = Backend(name, spec, log_dir)
    try:
        be._spawn()
        be._handshake()
        tools = be.list_tools()
    finally:
        be.shutdown()
    old = {t.get("name") for t in spec.get("tools") or []}
    new = {t.get("name") for t in tools}
    spec["tools"] = tools
    spec["harvested_at"] = _now()
    _atomic_write_json(os.path.abspath(config_path), cfg)
    return {"backend": name, "tools": len(tools),
            "added": sorted(new - old), "removed": sorted(old - new)}


class Gateway:
    def __init__(self, config_path, expose=None):
        with open(config_path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        # what tools/list shows (R583): "meta" = the few META_TOOLS, "all" =
        # every backend tool. Order: --expose, env, config "expose", default.
        mode = expose or os.environ.get("MCP_GATEWAY_EXPOSE") or cfg.get("expose")
        self.expose = mode if mode in ("meta", "all") else "meta"
        self.config_path = os.path.abspath(config_path)
        kind, path = state_target(cfg)
        self.per_pid = kind == "dir"
        self.state_file = (os.path.join(path, "%d.json" % os.getpid())
                           if self.per_pid else path)
        self.log_dir = _log_dir(kind, path)
        os.makedirs(self.log_dir, exist_ok=True)
        self.backends = {}
        self.tool_map = {}   # exposed name -> (backend, original tool name)
        for name, spec in cfg.get("backends", {}).items():
            be = Backend(name, spec, self.log_dir)
            self.backends[name] = be
            for t in be.tools:
                self.tool_map["%s__%s" % (name, t["name"])] = (name, t["name"])
        self.status = "stopped"
        self.started_at = None
        self.last_error = None
        self._out_lock = threading.Lock()

    # --- state ----------------------------------------------------------
    def write_state(self):
        state = {
            "schema_version": SCHEMA_VERSION,
            "gateway": {
                "status": self.status,
                "pid": os.getpid() if self.status == "running" else None,
                "started_at": self.started_at,
                "updated_at": _now(),
                "config_path": self.config_path,
                "last_error": self.last_error,
            },
            "backends": [b.snapshot() for b in self.backends.values()],
        }
        try:
            _atomic_write_json(self.state_file, state)
        except Exception:
            pass  # never let a state-write failure kill the proxy

    # --- JSON-RPC output ------------------------------------------------
    def _reply(self, msg):
        with self._out_lock:
            data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()

    def _result(self, rid, result):
        self._reply({"jsonrpc": "2.0", "id": rid, "result": result})

    def _error(self, rid, code, message):
        self._reply({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

    # --- meta tools (R583) ---------------------------------------------
    def _backend_line(self, be):
        names = [t.get("name", "") for t in be.tools]
        desc = be.description
        if not desc:
            desc = "e.g. " + ", ".join(names[:6]) + (", ..." if len(names) > 6 else "")
        return "%s (%d tools): %s" % (be.name, len(names), desc)

    def _instructions(self):
        return (
            "This gateway fronts %d tools on %d backends; they are NOT listed "
            "one by one. Backends: %s. Find a tool with search_tools (or "
            "list_backends), read its parameters with describe_tool, then run "
            "it with call_tool using the full name <backend>__<tool>."
            % (len(self.tool_map), len(self.backends),
               "; ".join("%s (%d)" % (n, len(b.tools))
                         for n, b in self.backends.items()) or "none"))

    def _meta_tools(self):
        backends = ", ".join(self.backends) or "none"
        return [
            {"name": "list_backends",
             "description": "List the backends behind this gateway (%s) with a "
                            "one-line summary and tool count each." % backends,
             "inputSchema": {"type": "object", "properties": {}}},
            {"name": "search_tools",
             "description": "Search the gateway's tools by keyword (matched in "
                            "tool names and descriptions). Returns full tool "
                            "names with a one-line description. Give only "
                            "`backend` to list every tool of that backend.",
             "inputSchema": {"type": "object", "properties": {
                 "query": {"type": "string",
                           "description": "space-separated keywords"},
                 "backend": {"type": "string",
                             "description": "restrict to one backend"},
                 "limit": {"type": "integer",
                           "description": "max results (default %d)" % SEARCH_LIMIT},
             }}},
            {"name": "describe_tool",
             "description": "Show the full description and input schema of one "
                            "or more gateway tools, by full name "
                            "<backend>__<tool>.",
             "inputSchema": {"type": "object", "properties": {
                 "tool": {"type": "string",
                          "description": "full tool name, e.g. playwright__browser_navigate"},
                 "tools": {"type": "array", "items": {"type": "string"},
                           "description": "several full tool names at once"},
             }}},
            {"name": "call_tool",
             "description": "Call a gateway tool by full name <backend>__<tool> "
                            "with its arguments (see describe_tool). The "
                            "backend starts on first use.",
             "inputSchema": {"type": "object", "properties": {
                 "tool": {"type": "string", "description": "full tool name"},
                 "arguments": {"type": "object",
                               "description": "the tool's own arguments"},
             }, "required": ["tool"]}},
        ]

    def _text(self, rid, text, is_error=False):
        res = {"content": [{"type": "text", "text": text}]}
        if is_error:
            res["isError"] = True
        self._result(rid, res)

    def _unknown(self, exposed):
        near = difflib.get_close_matches(str(exposed), list(self.tool_map), n=5, cutoff=0.5)
        if not near and isinstance(exposed, str):
            # a bare tool name without the backend prefix
            near = [k for k in self.tool_map if k.split("__", 1)[1] == exposed][:5]
        hint = (" Did you mean: %s?" % ", ".join(near)) if near else " Use search_tools."
        return "unknown tool: %r.%s" % (exposed, hint)

    def _search(self, args):
        words = str(args.get("query") or "").lower().split()
        only = args.get("backend")
        try:
            limit = max(1, int(args.get("limit") or SEARCH_LIMIT))
        except (TypeError, ValueError):
            limit = SEARCH_LIMIT
        if only and only not in self.backends:
            return "unknown backend: %r. Backends: %s" % (only, ", ".join(self.backends))
        if not words and not only:
            return "give `query` keywords and/or a `backend`. Backends: %s" % ", ".join(self.backends)
        scored = []
        order = 0
        for name, be in self.backends.items():
            if only and name != only:
                continue
            for t in be.tools:
                full = "%s__%s" % (name, t["name"])
                desc = " ".join(str(t.get("description") or "").split())
                lname, ldesc = full.lower(), desc.lower()
                in_name = sum(1 for w in words if w in lname)
                hit = sum(1 for w in words if w in lname or w in ldesc)
                order += 1
                if words and not hit:
                    continue
                scored.append((-hit, -in_name, order, full, desc))
        if words and any(-s[0] == len(words) for s in scored):
            scored = [s for s in scored if -s[0] == len(words)]   # all-keyword matches win
        scored.sort()
        if not words:
            limit = max(limit, len(scored))      # a backend listing is never cut
        lines = []
        for _h, _n, _o, full, desc in scored[:limit]:
            if len(desc) > 160:
                desc = desc[:157] + "..."
            lines.append("%s - %s" % (full, desc) if desc else full)
        if not lines:
            return "no tool matches %r. Try other keywords or list_backends." % " ".join(words)
        if len(scored) > limit:
            lines.append("(%d more; narrow the query or raise `limit`)" % (len(scored) - limit))
        return "\n".join(lines)

    def _describe(self, args):
        names = []
        if isinstance(args.get("tool"), str):
            names.append(args["tool"])
        if isinstance(args.get("tools"), list):
            names.extend(args["tools"])
        if not names:
            return "give `tool` (a full name <backend>__<tool>)", True
        out, bad = [], False
        for exposed in names:
            route = self.tool_map.get(exposed) if isinstance(exposed, str) else None
            if not route:
                out.append(self._unknown(exposed))
                bad = True
                continue
            be_name, tool = route
            spec = next(t for t in self.backends[be_name].tools if t["name"] == tool)
            item = dict(spec)
            item["name"] = exposed
            out.append(json.dumps(item, ensure_ascii=False, indent=1))
        return "\n\n".join(out), bad and len(out) == 1

    def _handle_meta(self, rid, name, args):
        if name == "list_backends":
            self._text(rid, "\n".join(self._backend_line(b) for b in self.backends.values())
                       or "no backends configured")
        elif name == "search_tools":
            self._text(rid, self._search(args))
        elif name == "describe_tool":
            text, is_error = self._describe(args)
            self._text(rid, text, is_error)
        elif name == "call_tool":
            inner = args.get("arguments")
            if isinstance(inner, str):           # tolerate a JSON-encoded object
                try:
                    inner = json.loads(inner) if inner.strip() else {}
                except json.JSONDecodeError:
                    self._text(rid, "`arguments` must be an object", True)
                    return
            exposed = args.get("tool")
            if not isinstance(exposed, str) or exposed not in self.tool_map:
                self._text(rid, self._unknown(exposed), True)
                return
            self._handle_tools_call(rid, {"name": exposed, "arguments": inner})

    # --- request handling ----------------------------------------------
    def _tools_list(self):
        if self.expose == "meta":
            return {"tools": self._meta_tools()}
        tools = []
        for name, be in self.backends.items():
            for t in be.tools:
                item = dict(t)
                item["name"] = "%s__%s" % (name, t["name"])
                tools.append(item)
        return {"tools": tools}

    def _handle_tools_call(self, rid, params):
        exposed = (params or {}).get("name")
        route = self.tool_map.get(exposed) if isinstance(exposed, str) else None
        if not route and self.expose == "meta" and exposed in META_TOOLS:
            args = (params or {}).get("arguments")
            self._handle_meta(rid, exposed, args if isinstance(args, dict) else {})
            return
        if not route:
            self._error(rid, -32602, "unknown tool: %r" % exposed)
            return
        be_name, tool = route
        be = self.backends[be_name]
        try:
            resp = be.call_tool(tool, (params or {}).get("arguments"))
        except Exception as exc:  # transport failure: mark backend error
            be.last_error = {"message": str(exc), "at": _now()}
            be.status = "error"
            be.shutdown()
            self.write_state()
            self._error(rid, -32000, "backend %s failed: %s" % (be_name, exc))
            return
        self.write_state()
        if "error" in resp:
            self._error(rid, resp["error"].get("code", -32000),
                        resp["error"].get("message", "backend error"))
        else:
            self._result(rid, resp.get("result", {}))

    def handle(self, msg):
        method = msg.get("method")
        rid = msg.get("id")
        if method is None:
            return  # a response reached us; ignore
        if method == "initialize":
            res = {
                "protocolVersion": (msg.get("params") or {}).get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": GATEWAY_NAME, "version": GATEWAY_VERSION},
            }
            if self.expose == "meta":
                res["instructions"] = self._instructions()
            self._result(rid, res)
        elif method == "notifications/initialized" or method.startswith("notifications/"):
            return  # notification, no reply
        elif method == "ping":
            self._result(rid, {})
        elif method == "tools/list":
            self._result(rid, self._tools_list())
        elif method == "tools/call":
            self._handle_tools_call(rid, msg.get("params"))
        else:
            if rid is not None:
                self._error(rid, -32601, "method not found: %s" % method)

    # --- main loop ------------------------------------------------------
    def serve(self):
        self.status = "running"
        self.started_at = _now()
        self.write_state()

        def _bye(*_):
            self.shutdown()
            sys.exit(0)
        try:
            signal.signal(signal.SIGTERM, _bye)
        except (ValueError, AttributeError):
            pass

        try:
            for raw in iter(sys.stdin.buffer.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    self.last_error = {"message": "bad json on stdin: %s" % exc, "at": _now()}
                    self.write_state()
                    continue
                if isinstance(msg, list):          # JSON-RPC batch
                    for m in msg:
                        if isinstance(m, dict):
                            self.handle(m)
                elif isinstance(msg, dict):
                    self.handle(msg)
        finally:
            self.shutdown()

    def shutdown(self):
        for be in self.backends.values():
            be.shutdown()
        self.status = "stopped"
        if self.per_pid:
            # own file only: a stopped gateway leaves nothing behind (R3202)
            try:
                os.remove(self.state_file)
            except OSError:
                pass
        else:
            self.write_state()


def main(argv=None):
    p = argparse.ArgumentParser(prog="mcp_gateway", description=__doc__.split("\n\n")[0])
    p.add_argument("--config", help="backends config JSON (required to serve)")
    p.add_argument("--status", action="store_true",
                   help="print the current state JSON and exit")
    p.add_argument("--expose", choices=("meta", "all"),
                   help="what tools/list shows: 'meta' (default) = 4 meta tools "
                        "to search/describe/call; 'all' = every backend tool")
    p.add_argument("--harvest", metavar="BACKEND",
                   help="start BACKEND once, store its real tools/list as the "
                        "manifest in --config, print a summary and exit")
    a = p.parse_args(argv)

    if a.harvest:
        if not a.config:
            p.error("--harvest needs --config")
        print(json.dumps(harvest(a.config, a.harvest), ensure_ascii=False, indent=2))
        return 0

    if a.status:
        cfg = {}
        if a.config:
            try:
                with open(a.config, encoding="utf-8") as fh:
                    cfg = json.load(fh)
            except Exception:
                cfg = {}
        kind, path = state_target(cfg if isinstance(cfg, dict) else {})
        if kind == "dir":
            print(json.dumps(merged_status(path), ensure_ascii=False, indent=2))
            return 0
        if not os.path.exists(path):
            print(json.dumps({"schema_version": SCHEMA_VERSION,
                              "gateway": {"status": "stopped", "pid": None},
                              "backends": [], "note": "no state file at %s" % path},
                             ensure_ascii=False, indent=2))
            return 0
        with open(path, encoding="utf-8") as fh:
            sys.stdout.write(fh.read())
        return 0

    if not a.config:
        p.error("--config is required to serve (or pass --status)")
    Gateway(a.config, expose=a.expose).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
