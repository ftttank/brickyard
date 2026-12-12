"""R14207 (R14137-3): wake a sleeping daemon directly instead of having it re-read token files every poke_poll.

The daemon's run loop (`daemon/cli.py`) opens a UDP socket on 127.0.0.1 (a free port) and writes the port into
`wake.port` in the directories whose token files it used to poll: the board root (the `poke` token) and the family
runtime dir (`turn_poke`, the console's control files). Whoever advances one of those tokens then calls
`ring(<that dir>)`: one datagram to the port, nothing else. The daemon sleeps in `select` until a datagram comes or
its own deadline (the next due moment, else the hourly safety net) and only then reads the tokens to see what
changed, so the token files stay the truth and a ring is only "look now". A stray datagram only makes the loop
read the tokens and sleep again; a lost one waits for the next ring, due moment or the safety net.

Threads inside the daemon process (a merge train ended, a head plan finished, the cloud push thread, an instance
process exited) call `notify()`: the same datagram to every listener of this process.

Best effort everywhere: `ring` / `notify` never raise and never block (UDP to loopback). A `wake.port` left by a
daemon that died points at a closed port; a datagram there is dropped.
"""
import os
import select
import socket
import threading

PORT_FILE = 'wake.port'
# R14211 (R14137-1): the console listens too, under its own file in the same dirs (and in the member runner's
# home), so one ring reaches both and the open pages learn of a change without asking on a timer
CONSOLE_PORT_FILE = 'console.wake.port'
EVERYONE = (PORT_FILE, CONSOLE_PORT_FILE)
HOST = '127.0.0.1'
MSG = b'brickyard-wake'

_LOCK = threading.Lock()
_LISTENERS = []      # this process's open listeners (notify() rings each)


def port_path(d, name=PORT_FILE):
    return os.path.join(os.path.abspath(d), name)


def read_port(d, name=PORT_FILE):
    """-> the port written in `d`/`name` (wake.port), None when none / unreadable."""
    try:
        with open(port_path(d, name), encoding='utf-8') as fh:
            port = int((fh.read().split() or ['0'])[0])
    except (OSError, ValueError):
        return None
    return port if 0 < port < 65536 else None


def _send(port):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.sendto(MSG, (HOST, port))
        finally:
            s.close()
        return True
    except OSError:
        return False


def ring(d, names=EVERYONE):
    """Wake the listeners whose ports are in `d` (a board root or a family runtime dir): the daemon (wake.port)
    and the console (console.wake.port, R14211). -> True when a datagram was sent (not that anyone got it)."""
    if not d:
        return False
    sent = False
    for name in names:
        port = read_port(d, name)
        sent = (_send(port) if port else False) or sent
    return sent


def ring_console(d):
    """R14211: wake only the console listening in `d` (the daemon after a tick: ringing itself would loop)."""
    return ring(d, (CONSOLE_PORT_FILE,))


def notify():
    """Wake every listener of this process (threads of the daemon itself). -> how many were rung."""
    with _LOCK:
        ports = [x.port for x in _LISTENERS]
    return sum(1 for p in ports if _send(p))


class Listener:
    """The daemon's end (the console's with name=CONSOLE_PORT_FILE, R14211): bound at construction, its port
    written into each of `dirs` (more with `add`). `wait(timeout)` -> True when rung (every queued datagram is
    drained), False when the timeout ran out (None: no timeout). `close()` removes the port files that still hold
    its port."""

    def __init__(self, dirs, name=PORT_FILE):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.name = name
        self.dirs = []
        try:
            self.sock.bind((HOST, 0))
            self.sock.setblocking(False)
            self.port = self.sock.getsockname()[1]
            self.add(dirs)
        except Exception:
            self.sock.close()
            raise
        with _LOCK:
            _LISTENERS.append(self)

    def add(self, dirs):
        """Write this listener's port into each of `dirs` it has not written yet (or that lost it)."""
        for d in dirs:
            if not d:
                continue
            d = os.path.abspath(d)
            if d in self.dirs and read_port(d, self.name) == self.port:
                continue
            os.makedirs(d, exist_ok=True)
            _write(port_path(d, self.name), f'{self.port} {os.getpid()}\n')
            if d not in self.dirs:
                self.dirs.append(d)

    def wait(self, timeout):
        try:
            r, _, _ = select.select([self.sock], [], [], None if timeout is None else max(0.0, timeout))
        except (OSError, ValueError):
            return False
        if not r:
            return False
        self.drain()
        return True

    def drain(self):
        n = 0
        while True:
            try:
                self.sock.recvfrom(64)
                n += 1
            except (BlockingIOError, InterruptedError):
                return n
            except OSError:      # Windows: WSAECONNRESET from an ICMP reply; nothing to read
                return n

    def close(self):
        with _LOCK:
            if self in _LISTENERS:
                _LISTENERS.remove(self)
        for d in self.dirs:
            if read_port(d, self.name) == self.port:
                try:
                    os.remove(port_path(d, self.name))
                except OSError:
                    pass
        try:
            self.sock.close()
        except OSError:
            pass


def _write(path, text):
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)
    os.replace(tmp, path)
