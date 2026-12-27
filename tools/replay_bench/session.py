"""One long-lived `claude -p` conversation (stream-json both ways) for the `lead` and `fresh` arms.

Every message sent opens a new turn-N.jsonl in the session's folder, the layout the daemon's workers use, so meter.py
reads all arms alike."""
import json
import os
import queue
import subprocess
import threading
import time
import uuid

import common
import meter
import trial_runtime

QUIET_S = 20.0     # after the last background agent ended, the session gets this long to wake itself up


class Session:
    def __init__(self, folder, cwd, mcp_file, sid=None, cli=None):
        self.dir, self.cwd = folder, cwd
        self.sid = sid or str(uuid.uuid4())
        self.cli = cli or trial_runtime.PlainCli(**trial_runtime.options(mcp_file))
        self.proc = self.mark = self.out = None
        self.turn = 0
        self.q = None
        self.max_jobs = 0            # most background tasks at once (sub-agents of the lead)
        os.makedirs(folder, exist_ok=True)

    def start(self, resume=False):
        argv = self.cli.build_args(self.sid, self.cwd, {}, not resume, None, resident=True)
        kw = {'creationflags': 0x00000200 | 0x08000000} if os.name == 'nt' else {'start_new_session': True}
        self.err = open(os.path.join(self.dir, f'stderr-{self.turn + 1}.txt'), 'wb')
        self.proc = subprocess.Popen(argv, cwd=self.cwd, env=self.cli.child_env({}), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=self.err, **kw)
        self.mark = common.proc_mark(self.proc.pid)
        self.q = queue.Queue()
        self.q.put(json.dumps(meter.PROCESS))      # first line of this process's log: the CLI's totals start again here
        threading.Thread(target=self._read, args=(self.proc, self.q), daemon=True).start()
        return self

    @staticmethod
    def _read(proc, q):
        for raw in proc.stdout:
            q.put(raw.decode('utf-8', errors='replace').rstrip('\r\n'))
        q.put(None)

    def ask(self, text, deadline, poll=None):
        """Send one message and read until the conversation rests: its last event is a result, no background task runs,
        and it did not wake itself up again. -> {ok, text}. Past `deadline`: TimeoutError. The process gone: EOFError.
        `poll()` is called about once a second (kill timer, limits)."""
        self.turn += 1
        with open(os.path.join(self.dir, f'turn-{self.turn}.prompt.md'), 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
        msg = {'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'text', 'text': text}]}}
        try:
            self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + '\n').encode('utf-8'))
            self.proc.stdin.flush()
        except OSError:
            raise EOFError('the session is gone')
        res, jobs, had_jobs, rest = None, 0, False, None
        with open(os.path.join(self.dir, f'turn-{self.turn}.jsonl'), 'a', encoding='utf-8', newline='\n') as out:
            while True:
                if poll:
                    poll()
                if time.time() > deadline:
                    raise TimeoutError('over the time limit')
                if res is not None and not jobs and (not had_jobs or time.time() - rest >= QUIET_S):
                    return res
                try:
                    line = self.q.get(timeout=1.0)
                except queue.Empty:
                    continue
                if line is None:
                    raise EOFError('the session ended')
                out.write(line + '\n')
                out.flush()
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                t = o.get('type')
                if t == 'result':
                    res = {'ok': not o.get('is_error') and o.get('subtype', 'success') == 'success',
                           'text': str(o.get('result') or '')}
                    rest = time.time()
                elif t == 'system' and o.get('subtype') == 'background_tasks_changed':
                    jobs = len(o.get('tasks') or [])
                    self.max_jobs = max(self.max_jobs, jobs)
                    had_jobs = had_jobs or bool(jobs)
                    rest = time.time()
                elif t in ('assistant', 'user'):
                    res = None

    def kill(self):
        """As a crash would: the whole process tree, at once."""
        return common.end_tree(self.mark)

    def close(self):
        """Let it end by itself (its input closes), then make sure."""
        if not self.proc:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(20)
        except subprocess.TimeoutExpired:
            self.kill()
        self.err.close()
        self.proc = None
