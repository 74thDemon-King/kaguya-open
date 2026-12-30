"""The main thread's run loop, lent to one bounded speech render at a time (docs/VOICE.md).

macOS delivers AVSpeechSynthesizer's in-memory render (``writeUtterance``) to the **main**
thread's run loop, whichever thread starts it. A thread with no run-loop sources gets
nothing: its run loop returns at once, so a render started there never receives a buffer.
The desktop server answers each request on a worker thread, so speech could never be
rendered there.

So the desktop launcher (``python3 -m kaguya_desktop``) runs the HTTP server on a thread and
keeps the main thread here, in ``MainLoop.serve``. It is idle: it blocks on an event and runs
nothing until a render asks for it. While one render is in progress, and only until that
render finishes or reaches its deadline, the main thread runs its run loop in short steps,
so macOS can deliver that render's buffers. Then it goes back to waiting. There is no timer
and no polling between renders, no thread is started here, and one render at a time may
borrow the loop.

The render itself, and its voice guard, stay on the calling thread. The main thread only
turns the run loop the render hands it and runs the render's own buffer callback. Nothing
here imports a runtime: the step to run is given by the caller.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

# How long the main thread may take to stop turning the loop once a render is finished.
RELEASE_SECONDS = 1.0

_HOST: Optional["MainLoop"] = None


def host() -> Optional["MainLoop"]:
    """The main loop lent by this process, if any (only the desktop launcher lends one)."""
    return _HOST


def on_main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


class Busy(RuntimeError):
    """Another render already holds the main loop."""


class MainLoop:
    def __init__(self) -> None:
        self._wake = threading.Event()        # a render asks, or serving should stop
        self._released = threading.Event()    # the main thread stopped turning the loop
        self._released.set()
        self._hold = threading.Lock()         # one render at a time
        self._step: Optional[Callable[[], None]] = None
        self._until = 0.0
        self._finished = threading.Event()
        self._stopping = False
        self.served = 0                       # renders lent the loop (for tests)

    def install(self) -> "MainLoop":
        global _HOST
        _HOST = self
        return self

    def uninstall(self) -> None:
        global _HOST
        if _HOST is self:
            _HOST = None

    def stop(self) -> None:
        self._stopping = True
        self._finished.set()
        self._wake.set()

    def serve(self) -> None:
        """On the main thread: wait, idle, until a render asks; turn the loop for it only
        while it lasts; wait again. Returns when ``stop`` is called."""
        if not on_main_thread():
            raise RuntimeError("only the main thread can lend its run loop")
        while True:
            self._wake.wait()                 # blocks without a timeout: nothing runs here
            self._wake.clear()
            if self._stopping:
                self._released.set()
                return
            step = self._step
            try:
                while (step is not None and not self._finished.is_set()
                       and time.monotonic() < self._until):
                    step()                    # one short, bounded run-loop step
            except Exception:
                pass                          # a failed step ends this render's loan only
            finally:
                self._step = None
                self._released.set()

    def lend(self, step: Callable[[], None], until: float) -> "Loan":
        """From the thread doing a render: the main thread turns ``step`` until the loan
        ends or ``until`` (a ``time.monotonic`` deadline) passes."""
        if not self._hold.acquire(blocking=False):
            raise Busy("the main run loop is already lent to another render")
        self._finished.clear()
        self._released.clear()
        self._step, self._until = step, until
        self.served += 1
        self._wake.set()
        return Loan(self)

    def _end(self) -> None:
        self._finished.set()
        self._released.wait(RELEASE_SECONDS)  # no callback may run after the render ends
        self._step = None
        self._hold.release()


class Loan:
    def __init__(self, loop: MainLoop):
        self._loop = loop

    def __enter__(self) -> "Loan":
        return self

    def __exit__(self, *exc) -> bool:
        self._loop._end()
        return False

    def wait(self, finished: Callable[[], bool], pause: float, steps: int) -> bool:
        """On the render's thread: check ``finished`` every ``pause`` seconds, at most
        ``steps`` times (the render's own bound). True once it is finished."""
        resting = threading.Event()          # never set: only a bounded pause
        for _ in range(max(0, int(steps))):
            if finished():
                return True
            resting.wait(pause)
        return finished()
