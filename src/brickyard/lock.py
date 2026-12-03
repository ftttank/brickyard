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
