"""Cross-process exclusive lock on a lock file.

Uses OS byte-range / flock locks, which the OS releases when the holder dies,
so there is no stale-lock cleanup to get wrong.
"""
import errno
import os
import time

if os.name == 'nt':
    import msvcrt

    BUSY = (errno.EACCES, errno.EDEADLK)     # LK_NBLCK on a byte another handle holds

    def _try(fd, strict=False):
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError as e:
            if strict and e.errno not in BUSY:
                raise
            return False

    def _unlock(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    BUSY = (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES)

    def _try(fd, strict=False):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as e:
            if strict and e.errno not in BUSY:
                raise
            return False

    def _unlock(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)


class LockTimeout(RuntimeError):
    pass


class FileLock:
    """`strict`: a locking error that is not contention (e.g. a file system without locks) raises OSError
    instead of counting as held by someone else until the timeout."""

    def __init__(self, path, timeout=15.0, strict=False):
        self.path = path
        self.timeout = timeout
        self.strict = strict
        self.fd = None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        deadline = time.monotonic() + self.timeout
        delay = 0.002
        try:
            while not _try(self.fd, self.strict):
                if time.monotonic() > deadline:
                    raise LockTimeout(self.path)
                time.sleep(delay)
                delay = min(delay * 2, 0.05)
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise
        return self

    def __exit__(self, *exc):
        try:
            _unlock(self.fd)
        finally:
            os.close(self.fd)
            self.fd = None


BASE_LOCK_TIMEOUT = 100.0   # under an instance's 2-minute command limit; the holders keep it for seconds


def base_lock_path(repo):
    """R9083-3: the lock file of a repo's main checkout base (one per repo on this machine, outside the repo so it
    is never a tracked or untracked file of it)."""
    import hashlib
    import tempfile
    key = os.path.normcase(os.path.abspath(repo)).rstrip('\\/')
    return os.path.join(tempfile.gettempdir(), f'brickyard-base-{hashlib.sha1(key.encode()).hexdigest()[:12]}.lock')


def base_lock(repo, timeout=BASE_LOCK_TIMEOUT):
    """R9083-3: what moves base in a repo's main checkout takes this lock: the merge train while it joins the
    remote (join) and while it fast-forwards (ff), the push thread's fast-forward to a newer remote (cloudsync,
    R10653; its fetch and push do not move base and take no lock), and a direct knowledge commit
    (`ab plan knowledge commit`, knowstale). So a commit made during those steps waits for them, not the reverse."""
    return FileLock(base_lock_path(repo), timeout=timeout)
