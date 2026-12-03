"""Minimal stub MCP backend for gateway acceptance (R2630).

A tiny newline-delimited JSON-RPC MCP server exposing one tool, ``echo``, which
returns the arguments it was given. On startup it appends one line
``<iso>\\tpid=<pid>`` to its start log (env ``STUB_START_LOG``, else
``stub_start.log`` next to this file). The start log lets a test prove the
gateway starts this backend exactly once: one line after the first call, still
one line after the second (process reused).

Run standalone (for manual poking):
    python stub_backend.py < requests.jsonl
"""
import datetime
import json
import os
import sys

PROTOCOL_VERSION = "2024-11-05"

ECHO_TOOL = {
    "name": "echo",
    "description": "Return the arguments passed to it (gateway stub).",
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "additionalProperties": True,
    },
}


def _start_log():
    return os.environ.get("STUB_START_LOG") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "stub_start.log")


def _record_start():
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    try:
        with open(_start_log(), "a", encoding="utf-8") as fh:
            fh.write("%s\tpid=%d\n" % (ts, os.getpid()))
    except Exception:
        pass


def _send(msg):
    sys.stdout.buffer.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def _result(rid, result):
    _send({"jsonrpc": "2.0", "id": rid, "result": result})


def handle(msg):
    method = msg.get("method")
    rid = msg.get("id")
    if method is None:
        return
    if method == "initialize":
        _result(rid, {
            "protocolVersion": (msg.get("params") or {}).get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "stub-backend", "version": "0.1.0"},
        })
    elif method.startswith("notifications/"):
        return
    elif method == "ping":
        _result(rid, {})
    elif method == "tools/list":
        _result(rid, {"tools": [ECHO_TOOL]})
    elif method == "tools/call":
        params = msg.get("params") or {}
        if params.get("name") != "echo":
            _send({"jsonrpc": "2.0", "id": rid,
                   "error": {"code": -32602, "message": "unknown tool"}})
            return
        args = params.get("arguments") or {}
        _result(rid, {"content": [{"type": "text",
                                   "text": "echo: " + json.dumps(args, ensure_ascii=False)}]})
    else:
        if rid is not None:
            _send({"jsonrpc": "2.0", "id": rid,
                   "error": {"code": -32601, "message": "method not found: %s" % method}})


def _spawn_grandchild():
    """Env STUB_CHILD_PID_FILE: start a long-sleeping child and write its pid
    there, so a test can check the gateway kills the whole tree (R3182)."""
    path = os.environ.get("STUB_CHILD_PID_FILE")
    if not path:
        return
    import subprocess
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(str(child.pid))


def main():
    _record_start()
    _spawn_grandchild()
    for raw in iter(sys.stdin.buffer.readline, b""):
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(msg, dict):
            handle(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
