# Lazy MCP gateway (R2630)

One stdio MCP server that fronts several backend MCP servers. A session connects
to this single entry point; each backend is a child process started **lazily** on
its first `tools/call` and reused thereafter. Pure Python stdlib — no third-party
dependencies.

This is the **part-1** deliverable: the gateway body + a frozen state interface,
validated against a stub backend. Real backends (playwright, outlook-local, etc.) and the
`~/.claude.json` change are part 2 (see R2624).

## Why a thin home-grown gateway (selection rationale)

Baseline (knowledge `env:claude-mcp-config`): Claude Code currently has **no**
local stdio MCP backend configured — this is a from-zero wiring job, not a
migration. That removes the main reason to adopt a heavy community gateway
(mcp-proxy / metamcp / 1mcp / mcpgateway): their value is config import, web
admin UIs, auth brokering and multi-transport fan-out — none of which part 1
needs, and several of which pull in Node/uvx runtimes or lean on Linux stdio
behaviour. What part 1 *does* need is (a) one stdio entry point, (b) precise lazy
start + reuse, and (c) a **state file whose exact path and schema the UI (R2625)
can hard-code**. Owning ~250 lines of stdlib gives us that contract directly and
keeps the daemon-hosted process dependency-free on Windows. If a backend later
needs SSE/HTTP transport or OAuth, revisit adopting a community proxy for that
backend specifically.

### Lazy-loading design point (tools/list vs first tools/call)

`tools/list` is answered from a **static per-backend manifest** kept in the
config (`backends.<name>.tools`), *without* starting any backend. Tool names are
namespaced `<backend>__<tool>` so a later `tools/call` routes unambiguously. The
backend process spawns only on the **first `tools/call`** that targets it, then
stays hot and is reused.

Trade-off: a session's first act is usually `tools/list`; starting every backend
to enumerate tools would defeat laziness and pay all startup costs up front. The
cost of the static-manifest choice is that the manifest must be supplied in
config (or harvested once and cached there); if a backend's real tool set drifts
from its manifest, `tools/list` is stale until the manifest is refreshed. For a
small curated backend set that is the right call. To fill or refresh a manifest
(after adding a backend or bumping its pinned version — pin it, never `@latest`):

    python mcp_gateway.py --config backends.json --harvest <backend>

starts that backend once, stores its live `tools/list` as `backends.<name>.tools`
(plus `harvested_at`), prints the added/removed tool names and stops it (R3182).

Start a backend's real server directly (e.g. `node .../cli.js`, not `cmd /c npx`)
where you can. On shutdown the gateway kills the backend's whole process tree
(Windows `taskkill /T /F`, POSIX the process group), so a wrapper no longer
leaves an orphan, but a direct start is one process instead of three.

### A backend that waits for a person: `probe` (R17135)

`"probe": {"tool", "arguments", "timeout", "hint"}` on a backend makes the gateway
send that cheap call before every real one. No answer within `timeout` seconds: the
backend is killed and the call fails with `hint`; an error answer is returned as the
call's own result. The real call has no time limit, so a long one is never cut.

The browser is two backends. `playwright` (`--isolated`) opens its own browser window
per gateway: no approval, no logins. `playwright-user-chrome` (`--extension`) drives
the user's own Chrome, for the tasks that need a login there; the user must click
Allow, so it carries a probe (`browser_tabs` `{"action": "list"}`, 60 s).

## Meta mode (R583, the default): four tools instead of the whole list

With ~200 backend tools, the names alone cost context in every session. By
default `tools/list` therefore returns only four meta tools, and `initialize`
carries an `instructions` line naming the backends and their tool counts:

| tool | arguments | does |
|---|---|---|
| `list_backends` | – | one line per backend: tool count + summary (config `backends.<name>.description`, else the first tool names) |
| `search_tools` | `query`, `backend`, `limit` | keyword search over names + descriptions; only `backend` = list that backend |
| `describe_tool` | `tool` or `tools` | full description + input schema, by `<backend>__<tool>` |
| `call_tool` | `tool`, `arguments` | forwards to the backend (lazy start), result returned unchanged |

Lookups never start a backend. The set of callable tools is the same as before;
a direct `tools/call` of `<backend>__<tool>` still routes. To list everything
again: `--expose all`, env `MCP_GATEWAY_EXPOSE=all`, or `"expose": "all"` in the
config (that order of precedence).

## Run

```sh
# serve on stdio (this is what a session / the daemon launches)
python mcp_gateway.py --config backends.json

# print the current state JSON (a read-only query, also usable by the UI)
python mcp_gateway.py --status --config backends.json
```

`backends.example.json` is a ready template using the bundled stub backend. Copy
it to `backends.json` and edit.

## State interface (frozen — R2625 UI reads this)

- **Default (R3202): one file per gateway**, `~/.mcp-gateway/state/<pid>.json`
  (directory: config `state_dir` → env `MCP_GATEWAY_STATE_DIR` → this default).
  Every board instance runs its own gateway, so a shared file meant "last writer
  wins" (an old gateway's exit wrote its old backend list back). A gateway deletes
  its own file on a clean exit; a file whose pid is dead is a crash leftover.
  `--status` prints the live files merged (`gateway.count`, `gateway.pids`,
  backend union with the newest gateway's list first, `gateways[].differs`);
  the console merges the same way and deletes dead-pid files.
- **Single shared file (old layout, still honoured):** config `state_file` →
  env `MCP_GATEWAY_STATE`. Then the schema below is the whole file and shutdown
  writes `status: stopped` into it. `logs/` sits next to the state file / dir.
- **Written atomically** (temp file + `os.replace`), so a reader never sees a
  half-written file. Read it as a whole; retry once on `JSONDecodeError`.
- **Refresh timing:** written on gateway startup, on every backend state change
  (lazy→hot, →error), after every `tools/call` completes, and on shutdown
  (`gateway.status` → `stopped`). `gateway.updated_at` is refreshed on each write.

### Schema (`schema_version: 1`)

```jsonc
{
  "schema_version": 1,
  "gateway": {
    "status": "running" | "stopped",   // "running" only while the process lives
    "pid": 12345 | null,               // null when status == "stopped"
    "started_at": "2026-11-20T12:00:00Z" | null,   // ISO-8601 UTC
    "updated_at": "2026-11-20T12:05:00Z",          // ISO-8601 UTC, every write
    "config_path": "C:/.../backends.json",
    "last_error": null | { "message": "string", "at": "ISO-8601 UTC" }
  },
  "backends": [
    {
      "name": "stub",
      "status": "lazy" | "hot" | "error",  // lazy=not yet started, hot=running+reused, error=last call failed
      "pid": 23456 | null,                 // null while lazy
      "started_at": "ISO-8601 UTC" | null, // when it was spawned
      "tools": ["echo"],                   // original (un-namespaced) tool names; exposed as stub__echo
      "call_count": 2,                     // tools/call forwarded to this backend
      "last_error": null | { "message": "string", "at": "ISO-8601 UTC" }
    }
  ]
}
```

**Liveness note for the UI:** on a hard crash the gateway cannot flip `status` to
`stopped`, so the file may read `running` with a dead `pid`. The UI should treat
`running` as authoritative only if `pid` is alive; otherwise show *stopped
(crashed)*. Per R2616 the daemon auto-restarts the gateway on crash, so a stale
`running` is transient.

## Daemon hosting (for part 2)

- **Launch command:** `python <abs>/tools/mcp-gateway/mcp_gateway.py --config <abs>/backends.json`
- **Working directory:** the `tools/mcp-gateway/` dir (so a relative
  `command` in `backends.json` resolves), or use absolute backend commands.
- **Liveness:** process alive == serving; crash == exit. State file + pid give a
  secondary check. No ports, no PID file of its own (the state file carries pid).
- Part 2 wires this into the daemon's process supervisor and points
  `~/.claude.json` `mcpServers` at it (pre-authorized, R2616 B; back up first).

## Files

- `mcp_gateway.py` — the gateway (serve + `--status`). Run it from its place in the repository, not from a copy:
  it reads its texts with `../../src/brickyard/prompttext.py`.
- `mcp_gateway.prompts.md` — the words it gives a session (instructions, tool descriptions, refusals).
- `stub_backend.py` — minimal echo MCP backend, for acceptance.
- `backends.example.json` — config template.
