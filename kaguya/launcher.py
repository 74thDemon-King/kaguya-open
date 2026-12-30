"""The macOS platform adapter (Milestones 10 and 11): the only process starts in Kaguya.

This is the only module in the package allowed to start a process
(tests/test_invariants.NoNetworkTest and tests/test_automation.LauncherTest).
It never uses a shell and never takes a path, a command string or extra
arguments from a caller. It can run exactly these commands::

    /usr/bin/open -b BUNDLE.ID     (a registered bundle identifier), or
    /usr/bin/open -a NAME          (an exact application name), and
    /usr/sbin/screencapture -x -t png -m PATH        (the main display), or
    /usr/sbin/screencapture -x -t png -D N PATH      (a display the owner selected)

Names and bundle identifiers are validated: a name has no slash and cannot
start with a dash, and a bundle identifier is dotted letters, digits and
dashes. Whether a name may be opened is decided by the owner's allowlist
before this module is called (``automation.py``).

A screen capture writes one PNG into a new private temporary folder that this
module creates, and ``captured_screen`` deletes that folder when the caller is
done, whether the action completed or failed. The path never leaves the
``with`` block. Nothing here runs on a timer or in a loop. Tests replace
``subprocess.run`` with a fake; no test launches anything or captures a screen.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from typing import Iterator, List, Optional, Union

from .errors import KaguyaError

OPEN = "/usr/bin/open"
SCREENCAPTURE = "/usr/sbin/screencapture"
CAPTURE_PREFIX = "kaguya-capture-"
CAPTURE_NAME = "screen.png"
MAX_DISPLAY = 16
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
BUNDLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9][A-Za-z0-9-]*)+$")


class LaunchRefused(KaguyaError):
    """The identifier is not a plain application name or bundle identifier."""


class ScreenAccessDenied(KaguyaError):
    """macOS did not allow the capture (Screen Recording permission). Never bypassed."""
    recovery = ("macOS did not allow screen recording. If you want Kaguya to capture, allow "
                "it for the app that runs Kaguya (your terminal) in System Settings > Privacy "
                "& Security > Screen Recording, then try again. Kaguya does not work around "
                "this permission.")


class CaptureFailed(KaguyaError):
    """The capture did not produce an image for another reason."""


def valid_name(name: str) -> bool:
    return bool(name) and bool(NAME.match(name)) and ".." not in name


def valid_bundle(bundle_id: str) -> bool:
    return bool(bundle_id) and len(bundle_id) <= 155 and bool(BUNDLE.match(bundle_id))


def argv(name: str, bundle_id: Optional[str] = None) -> List[str]:
    """The exact argument list, or LaunchRefused. Never a shell string."""
    if bundle_id is not None:
        if not valid_bundle(bundle_id):
            raise LaunchRefused("not a bundle identifier (letters, digits, dashes and dots)")
        return [OPEN, "-b", bundle_id]
    if not valid_name(name):
        raise LaunchRefused("not a plain application name (no paths, no leading dash)")
    return [OPEN, "-a", name]


def open_application(name: str, bundle_id: Optional[str] = None) -> None:
    """Ask macOS to open the application. Raises on failure; returns nothing."""
    subprocess.run(argv(name, bundle_id), check=True, shell=False, timeout=15,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


# --- one-shot screen capture --------------------------------------------------------------

def valid_display(display: Union[str, int, None]) -> bool:
    """'current' (the main display), or an explicitly selected display number 1..16."""
    if display == "current":
        return True
    return isinstance(display, int) and not isinstance(display, bool) and \
        1 <= display <= MAX_DISPLAY


def capture_argv(path: str, display: Union[str, int, None] = "current") -> List[str]:
    """The exact argument list for one capture into a folder this module created."""
    parent = os.path.dirname(path)
    if (not os.path.isabs(path) or os.path.basename(path) != CAPTURE_NAME
            or not os.path.basename(parent).startswith(CAPTURE_PREFIX)
            or os.path.dirname(parent) != os.path.realpath(tempfile.gettempdir())):
        raise LaunchRefused("a capture is written only to Kaguya's own temporary folder")
    if not valid_display(display):
        raise LaunchRefused(f"not a display: choose current or 1 to {MAX_DISPLAY}")
    where = ["-m"] if display in (None, "current") else ["-D", str(display)]
    # -x: no sound; -t png; -m or -D N: exactly one display, never all of them.
    return [SCREENCAPTURE, "-x", "-t", "png", *where, path]


DENIED_HINTS = ("not permitted", "permission", "not authorized", "could not create image")


@contextmanager
def captured_screen(display: Union[str, int, None] = "current") -> Iterator[str]:
    """Capture exactly one image, yield its temporary path, then delete it.

    The folder is deleted on every exit: success, failure or an error in the
    caller. Raises ScreenAccessDenied when macOS refuses, CaptureFailed otherwise.
    """
    folder = os.path.realpath(tempfile.mkdtemp(prefix=CAPTURE_PREFIX))  # mode 0700
    path = os.path.join(folder, CAPTURE_NAME)
    try:
        args = capture_argv(path, display)
        try:
            done = subprocess.run(args, check=False, shell=False, timeout=20,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE)
        except subprocess.TimeoutExpired:
            raise CaptureFailed("the capture did not finish in time")
        except OSError:
            raise CaptureFailed("the capture tool is not available")
        said = (done.stderr or b"").decode("utf-8", "replace").lower()
        if done.returncode != 0:
            if any(h in said for h in DENIED_HINTS):
                raise ScreenAccessDenied("macOS denied screen recording")
            raise CaptureFailed(f"the capture tool stopped (exit {done.returncode})")
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            # macOS writes nothing when Screen Recording is not allowed for this app.
            raise ScreenAccessDenied("macOS denied screen recording (no image was produced)")
        yield path
    finally:
        shutil.rmtree(folder, ignore_errors=True)
