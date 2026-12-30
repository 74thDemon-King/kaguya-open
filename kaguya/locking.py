"""Inter-process lock for a Kaguya data directory (standard library only).

One lock file (``<data dir>/.lock``) guards every JSON store write and every
audit-log read or append. It uses ``fcntl.flock``:

- The kernel releases a flock when its holder exits or crashes, so a lock
  file left behind by a dead process never blocks anyone: there is no stale
  lock to clean up. The file's text (pid and time of the last holder) is for
  diagnosis only and is never trusted.
- The lock file is never deleted, which avoids the race in which two
  processes lock two different files with the same name.
- The lock is re-entrant within one ``FileLock`` object, so a compound
  operation can hold it while calling helpers that also take it.

Limitations: one thread per process (the re-entrancy count is not
thread-aware), and flock is unreliable on network or cloud-synced folders,
so the data directory must be on a local disk.
"""

from __future__ import annotations

import fcntl
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from .errors import LockTimeout

DEFAULT_TIMEOUT = 10.0


class FileLock:
    def __init__(self, path: Path, timeout: float = DEFAULT_TIMEOUT, poll: float = 0.02):
        self.path = Path(path)
        self.timeout = timeout
        self.poll = poll
        self._fd = None
        self._depth = 0

    @property
    def held(self) -> bool:
        return self._depth > 0

    def acquire(self) -> None:
        if self._depth:
            self._depth += 1
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise LockTimeout(
                        "Another Kaguya process is writing to this data directory; "
                        "nothing was changed. Try again."
                    )
                time.sleep(self.poll)
        os.ftruncate(fd, 0)
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        os.write(fd, f"pid {os.getpid()} since {stamp}\n".encode())
        self._fd = fd
        self._depth = 1

    def release(self) -> None:
        if not self._depth:
            return
        self._depth -= 1
        if self._depth == 0:
            fd, self._fd = self._fd, None
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()
