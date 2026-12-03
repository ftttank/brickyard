"""Vendor-neutral model interface and a hard spending cap.

A ModelClient turns (system, messages, tools) into one assistant message.
Adapters implement it; the core never names a vendor.

Neutral message shapes:
  {'role': 'user', 'content': str}
  {'role': 'assistant', 'content': str, 'tool_calls': [{'id', 'name', 'args'}], 'raw': <adapter-opaque>}
  {'role': 'tool', 'tool_call_id': str, 'name': str, 'content': str}
Tool spec: {'name', 'description', 'parameters': <JSON schema object>}
"""
import json
import os
import stat
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from .lock import FileLock, LockTimeout


@dataclass
class Usage:
    input: int = 0          # all prompt tokens, cached included
    cached: int = 0
    output: int = 0         # response + reasoning
    usd: float = 0.0

    def add(self, o):
        self.input += o.input
        self.cached += o.cached
        self.output += o.output
        self.usd += o.usd


@dataclass
class Reply:
    message: dict
    usage: Usage = field(default_factory=Usage)


class ModelClient(Protocol):
    model: str

    def complete(self, system: str, messages: list, tools: list) -> Reply: ...

    def estimate_usd(self, system: str, messages: list, tools: list, max_output: int) -> float: ...


class BudgetExceeded(RuntimeError):
    pass


class Budget:
    """Cumulative spend ledger shared by every run on this machine (JSONL + lock).

    Before each call: refuse if spent + every caller's in-flight worst case + this estimate > cap.
    After each call: append the actual cost.
    In-flight worst cases live in `<ledger>.reserved` (one JSON line per call: pid, ctime, token, usd), so callers
    in other processes (one worker process per turn) count them too. An entry whose process has ended is ignored.
    """

    def __init__(self, ledger_path, cap_usd):
        self.path = ledger_path
        self.reserved_path = ledger_path + '.reserved'
        self.cap = float(cap_usd)
        self._mu = threading.Lock()
        self._me = None                     # (pid, creation time) of this process, read on first use
        os.makedirs(os.path.dirname(os.path.abspath(ledger_path)), exist_ok=True)

    def _lock(self):
        return FileLock(self.path + '.lock')

    def _whoami(self):
        if self._me is None or self._me[0] != os.getpid():
            from .procs import proc_ctime
            self._me = (os.getpid(), proc_ctime(os.getpid()))
        return self._me

    def _reservations(self):
        """The live entries of the reservations file (call with the lock held)."""
        try:
            with open(self.reserved_path, encoding='utf-8') as fh:
                lines = fh.read().splitlines()
        except OSError:
            return []
        from .procs import same_process
        seen, out = {}, []
        for line in lines:
            try:
                r = json.loads(line)
                pid, usd = int(r['pid']), float(r['usd'])
            except (ValueError, KeyError, TypeError):
                continue
            key = (pid, r.get('ctime'))
            if key not in seen:           # the creation time tells a reused pid from the one that reserved
                seen[key] = same_process(pid, r.get('ctime'))
            if seen[key]:
                out.append(dict(r, usd=usd))
        return out

    def _write_reservations(self, rows):
        with open(self.reserved_path, 'w', encoding='utf-8', newline='\n') as fh:
            fh.writelines(json.dumps(r) + '\n' for r in rows)

    def _drop(self, token):
        self._write_reservations([r for r in self._reservations() if r.get('token') != token])

    def reserved(self):
        """USD held by calls in flight right now, in every process."""
        with self._lock():
            return sum(r['usd'] for r in self._reservations())

    def spent(self):
        total = 0.0
        if os.path.exists(self.path):
            with open(self.path, encoding='utf-8') as fh:
                for line in fh:
                    try:
                        total += float(json.loads(line)['usd'])
                    except (ValueError, KeyError):
                        pass
        return total

    def check(self, estimate):
        """Reserve `estimate`; returns a token to pass to record()/release()."""
        with self._mu, self._lock():
            rows = self._reservations()
            s = self.spent() + sum(r['usd'] for r in rows)
            if s + estimate > self.cap:
                raise BudgetExceeded(f'spent+reserved ${s:.4f} + next call up to ${estimate:.4f} would exceed cap ${self.cap:.2f}')
            pid, ctime = self._whoami()
            token = uuid.uuid4().hex
            rows.append({'pid': pid, 'ctime': ctime, 'token': token, 'usd': float(estimate)})
            self._write_reservations(rows)      # also drops the entries of processes that have ended
            return token

    def release(self, token):
        with self._mu, self._lock():
            self._drop(token)

    def record(self, model, usage, tag='', token=None):
        with self._mu, self._lock():
            with open(self.path, 'a', encoding='utf-8') as fh:
                fh.write(json.dumps({'t': time.time(), 'model': model, 'tag': tag, 'input': usage.input,
                                     'cached': usage.cached, 'output': usage.output, 'usd': round(usage.usd, 6)}) + '\n')
            if token is not None:
                self._drop(token)


class Slots:
    """At most `n` holders at a time across the processes that share `root`: `n` lock files there, each held by
    one caller; the OS frees a slot when its holder dies. `with slots:` waits for a free one (a cross-process
    BoundedSemaphore). The default root is <temp>/brickyard-slots (the uid appended on POSIX, where /tmp is
    shared), so the processes of one user share the cap as long as they see the same temp directory (TEMP /
    TMPDIR). Every holder also takes one of `n` permits of this process, so a process never has more than `n`
    holders; when none of the lock files can be used (an unusable root, a file system without locks), only that
    per-process cap applies."""

    def __init__(self, name, n, root=None):
        self.name, self.n = name, max(1, int(n))
        if root is None:
            uid = getattr(os, 'getuid', None)
            root = os.path.join(tempfile.gettempdir(), 'brickyard-slots' + (f'-{uid()}' if uid else ''))
        self.root = root
        self._held = threading.local()
        self._local = threading.BoundedSemaphore(self.n)

    def _root_ok(self):
        try:
            os.makedirs(self.root, mode=0o700, exist_ok=True)
            st = os.lstat(self.root)
        except OSError:
            return False
        if not stat.S_ISDIR(st.st_mode):
            return False
        uid = getattr(os, 'getuid', None)
        # POSIX: a directory another user made, or one others may write to, could hold every slot forever
        return uid is None or (st.st_uid == uid() and not st.st_mode & 0o022)

    def _file_slot(self):
        """Wait for a free lock file -> its held FileLock, or None when none of the `n` files can be used."""
        delay = 0.02
        while True:
            failed = 0
            for i in range(self.n):
                lk = FileLock(os.path.join(self.root, f'{self.name}.{i}.lock'), timeout=0, strict=True)
                try:
                    lk.__enter__()
                except LockTimeout:
                    continue
                except OSError:             # this file cannot be opened or locked
                    failed += 1
                    continue
                return lk
            if failed == self.n:
                return None
            time.sleep(delay)
            delay = min(delay * 2, 0.5)

    def __enter__(self):
        self._local.acquire()
        try:
            lk = self._file_slot() if self._root_ok() else None
        except BaseException:
            self._local.release()
            raise
        if not hasattr(self._held, 'stack'):
            self._held.stack = []
        self._held.stack.append(lk)
        return self

    def __exit__(self, *exc):
        lk = self._held.stack.pop()
        try:
            if lk is not None:
                lk.__exit__(*exc)
        finally:
            self._local.release()


class MeteredClient:
    """Wraps a ModelClient with the budget gate."""

    def __init__(self, client, budget, max_output=None, tag=''):
        self.client, self.budget, self.tag = client, budget, tag
        self.max_output = max_output or getattr(client, 'max_output', 4096)
        self.model = client.model
        self.usage = Usage()

    def complete(self, system, messages, tools):
        token = self.budget.check(self.client.estimate_usd(system, messages, tools, self.max_output))
        try:
            r = self.client.complete(system, messages, tools)
        except BaseException:
            self.budget.release(token)
            raise
        self.budget.record(self.model, r.usage, self.tag, token)
        self.usage.add(r.usage)
        return r
