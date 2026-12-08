"""Acceptance for the lazy MCP gateway (R2630). Zero tokens: real subprocesses.

Proves: the gateway serves initialize/tools/list without starting any backend;
a tools/call reaches the stub backend; the stub is started lazily on the first
call and REUSED on the second (its start log has exactly one line); and the
state file reflects gateway + backend status.

Run: python -m unittest tests.test_mcp_gateway -v   (from the repo root)
"""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GW_DIR = os.path.join(os.path.dirname(HERE), "tools", "mcp-gateway")
GATEWAY = os.path.join(GW_DIR, "mcp_gateway.py")
STUB = os.path.join(GW_DIR, "stub_backend.py")
# the gateway's pid is checked against Popen.pid: a Windows venv python.exe is a launcher that runs the
# real interpreter as its child (another pid), so start the real one (the gateway needs no venv package)
REAL_PY = getattr(sys, "_base_executable", None) or sys.executable


def _alive(pid):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                             capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return str(pid) in out.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _reader(stream, q):
    for raw in iter(stream.readline, b""):
        q.put(raw)
    q.put(None)


class GatewayAcceptance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcpgw-")
        self.state_file = os.path.join(self.tmp, "state.json")
        self.stub_log = os.path.join(self.tmp, "stub_start.log")
        cfg = {
            "state_file": self.state_file,
            "backends": {
                "stub": {
                    "command": [sys.executable, STUB],
                    "env": {"STUB_START_LOG": self.stub_log},
                    "tools": [{
                        "name": "echo",
                        "description": "stub echo",
                        "inputSchema": {"type": "object"},
                    }],
                }
            },
        }
        self.config = os.path.join(self.tmp, "backends.json")
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)

    def _start(self, *extra):
        env = dict(os.environ)
        env.pop("MCP_GATEWAY_EXPOSE", None)
        env.pop("MCP_GATEWAY_STATE", None)
        self.proc = subprocess.Popen(
            [REAL_PY, GATEWAY, "--config", self.config] + list(extra),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=GW_DIR, env=env, bufsize=0)
        self.q = queue.Queue()
        self.t = threading.Thread(target=_reader, args=(self.proc.stdout, self.q), daemon=True)
        self.t.start()

    def _send(self, msg):
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def _recv(self):
        raw = self.q.get()              # R11189: no deadline (a closed stdout puts None)
        self.assertIsNotNone(raw, "gateway closed stdout unexpectedly")
        return json.loads(raw.decode("utf-8").strip())

    def tearDown(self):
        try:
            if self.proc.poll() is None:
                self.proc.stdin.close()
                self.proc.wait()        # R11189: no deadline
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass

    def _init(self):
        self._send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {}}})
        return self._recv()

    def _call(self, rid, name, arguments):
        self._send({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                    "params": {"name": name, "arguments": arguments}})
        r = self._recv()
        self.assertEqual(r["id"], rid)
        return r

    def _txt(self, r):
        return r["result"]["content"][0]["text"]

    def test_meta_mode_is_default_and_lists_only_meta_tools(self):
        """R583: by default tools/list shows the 4 meta tools, not the backend's."""
        self._start()
        r = self._init()
        self.assertIn("stub (1)", r["result"]["instructions"])
        self._send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in self._recv()["result"]["tools"]]
        self.assertEqual(names, ["list_backends", "search_tools", "describe_tool", "call_tool"])

        # looking things up never starts a backend
        self.assertIn("stub (1 tools)", self._txt(self._call(3, "list_backends", {})))
        self.assertIn("stub__echo - stub echo", self._txt(self._call(4, "search_tools", {"query": "ECHO"})))
        self.assertIn("stub__echo", self._txt(self._call(5, "search_tools", {"backend": "stub"})))
        self.assertIn("no tool matches", self._txt(self._call(6, "search_tools", {"query": "zzz"})))
        d = json.loads(self._txt(self._call(7, "describe_tool", {"tool": "stub__echo"})))
        self.assertEqual(d["name"], "stub__echo")
        self.assertEqual(d["inputSchema"], {"type": "object"})
        self.assertFalse(os.path.exists(self.stub_log), "lookups must not start the backend")

        # call_tool reaches the backend (lazy start), same as a direct call
        r = self._call(8, "call_tool", {"tool": "stub__echo", "arguments": {"text": "via-meta"}})
        self.assertIn("via-meta", json.dumps(r["result"]))
        r = self._call(9, "stub__echo", {"text": "direct"})     # direct name still routes
        self.assertIn("direct", json.dumps(r["result"]))
        with open(self.stub_log, encoding="utf-8") as fh:
            self.assertEqual(len([x for x in fh.read().splitlines() if x.strip()]), 1)

        # an unknown tool is an error result that names the near miss
        r = self._call(10, "call_tool", {"tool": "echo", "arguments": {}})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("stub__echo", self._txt(r))
        r = self._call(11, "describe_tool", {"tool": "stub__nope"})
        self.assertTrue(r["result"]["isError"])

    def test_expose_all_from_config_lists_backend_tools(self):
        """The way back: "expose": "all" in the config restores the full listing."""
        with open(self.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["expose"] = "all"
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        self._start()
        r = self._init()
        self.assertNotIn("instructions", r["result"])
        self._send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in self._recv()["result"]["tools"]]
        self.assertEqual(names, ["stub__echo"])
        # the meta names are not tools in this mode
        self.assertIn("error", self._call(3, "call_tool", {"tool": "stub__echo"}))

    def test_lazy_start_reuse_and_state(self):
        self._start("--expose", "all")
        # initialize
        self._send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {}}})
        r = self._recv()
        self.assertEqual(r["id"], 1)
        self.assertEqual(r["result"]["serverInfo"]["name"], "mcp-gateway")
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        # tools/list must NOT start the backend
        self._send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        r = self._recv()
        self.assertEqual(r["id"], 2)
        names = [t["name"] for t in r["result"]["tools"]]
        self.assertIn("stub__echo", names)
        self.assertFalse(os.path.exists(self.stub_log),
                         "tools/list must not start the backend")

        # first call -> lazy start
        self._send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "stub__echo", "arguments": {"text": "hi"}}})
        r = self._recv()
        self.assertEqual(r["id"], 3)
        self.assertIn("hi", json.dumps(r["result"]))

        # second call -> reuse
        self._send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "stub__echo", "arguments": {"text": "again"}}})
        r = self._recv()
        self.assertEqual(r["id"], 4)

        # the stub was started exactly once
        with open(self.stub_log, encoding="utf-8") as fh:
            lines = [x for x in fh.read().splitlines() if x.strip()]
        self.assertEqual(len(lines), 1, "backend should start once and be reused, got: %r" % lines)

        # state file reflects a running gateway + a hot backend with 2 calls
        with open(self.state_file, encoding="utf-8") as fh:
            st = json.load(fh)
        self.assertEqual(st["schema_version"], 1)
        self.assertEqual(st["gateway"]["status"], "running")
        be = st["backends"][0]
        self.assertEqual(be["name"], "stub")
        self.assertEqual(be["status"], "hot")
        self.assertEqual(be["call_count"], 2)
        self.assertEqual(be["tools"], ["echo"])

    def test_unknown_tool_errors(self):
        self._start()
        self._send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {}}})
        self._recv()
        self._send({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                    "params": {"name": "nope__nope", "arguments": {}}})
        r = self._recv()
        self.assertEqual(r["id"], 9)
        self.assertIn("error", r)

    def test_shutdown_kills_backend_grandchildren(self):
        """R3182: a backend behind a wrapper (cmd /c npx -> node) must not leave
        its real server orphaned when the gateway exits."""
        pid_file = os.path.join(self.tmp, "child.pid")
        with open(self.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["backends"]["stub"]["env"]["STUB_CHILD_PID_FILE"] = pid_file
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        self._start()
        self._init()
        self._call(2, "stub__echo", {"text": "x"})
        with open(pid_file, encoding="utf-8") as fh:
            child = int(fh.read().strip())
        self.assertTrue(_alive(child))
        self.proc.stdin.close()                 # session ends -> gateway shuts down
        self.proc.wait()                        # R11189: no deadline
        while _alive(child):                    # R11189: no deadline; a survivor hangs the suite's outer timeout
            time.sleep(0.2)

    def test_harvest_writes_manifest(self):
        """R3182: --harvest replaces the static manifest with the real tools/list."""
        with open(self.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["backends"]["stub"]["tools"] = [{"name": "stale"}]
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        self.proc = subprocess.Popen([sys.executable, "-c", "pass"])  # for tearDown
        out = subprocess.run([sys.executable, GATEWAY, "--config", self.config,
                              "--harvest", "stub"], capture_output=True, text=True,
                             encoding="utf-8", stdin=subprocess.DEVNULL)    # R11189: no deadline
        self.assertEqual(out.returncode, 0, out.stderr)
        summary = json.loads(out.stdout)
        self.assertEqual(summary["added"], ["echo"])
        self.assertEqual(summary["removed"], ["stale"])
        with open(self.config, encoding="utf-8") as fh:
            spec = json.load(fh)["backends"]["stub"]
        self.assertEqual([t["name"] for t in spec["tools"]], ["echo"])
        self.assertIn("properties", spec["tools"][0]["inputSchema"])
        self.assertIn("harvested_at", spec)

    def test_status_command(self):
        self._start()
        self._send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {}}})
        self._recv()
        out = subprocess.run([sys.executable, GATEWAY, "--status", "--config", self.config],
                             capture_output=True, text=True, encoding="utf-8",
                             stdin=subprocess.DEVNULL)
        self.assertEqual(out.returncode, 0)
        st = json.loads(out.stdout)
        self.assertEqual(st["gateway"]["status"], "running")

    def test_per_pid_state_file_merged_status_and_removed_on_exit(self):
        """R3202: without an explicit state_file each gateway writes <state_dir>/<pid>.json,
        --status merges the live ones, and a clean exit removes the gateway's own file."""
        sdir = os.path.join(self.tmp, "state")
        with open(self.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
        del cfg["state_file"]
        cfg["state_dir"] = sdir
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        # a crash leftover of a dead gateway with another backend list: not counted
        os.makedirs(sdir)
        with open(os.path.join(sdir, "99999999.json"), "w", encoding="utf-8") as fh:
            json.dump({"gateway": {"status": "running", "pid": 2 ** 31 - 1},
                       "backends": [{"name": "ghost", "status": "hot"}]}, fh)
        self._start()
        self._init()
        own = os.path.join(sdir, "%d.json" % self.proc.pid)
        self.assertTrue(os.path.isfile(own))
        env = dict(os.environ)
        env.pop("MCP_GATEWAY_STATE", None)
        out = subprocess.run([sys.executable, GATEWAY, "--status", "--config", self.config],
                             capture_output=True, text=True, encoding="utf-8",
                             stdin=subprocess.DEVNULL, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        st = json.loads(out.stdout)
        self.assertEqual(st["gateway"]["status"], "running")
        self.assertEqual(st["gateway"]["count"], 1)
        self.assertEqual(st["gateway"]["pids"], [self.proc.pid])
        self.assertEqual([b["name"] for b in st["backends"]], ["stub"])
        self.proc.stdin.close()
        self.proc.wait()                        # R11189: no deadline
        self.assertFalse(os.path.exists(own), "gateway left its state file behind")


if __name__ == "__main__":
    unittest.main()
